"""Append sanitized issue events. All callers hold the local report writer lock."""
from html import unescape
import json
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

from .batch import Batch, read, root
from .feishu import destination
from .feishu_report import Entry, SyncError, digest, entries
from .records import save
from .report import now


def invoke(*args, body=None):
    try:
        result = subprocess.run(["lark-cli", *args], input=body, capture_output=True, text=True, timeout=45)
    except FileNotFoundError:
        raise SyncError("未检测到 lark-cli") from None
    except (subprocess.TimeoutExpired, OSError, UnicodeError):
        raise SyncError("飞书命令超时或不可用，请检查网络与 CLI") from None
    if result.returncode:
        if result.returncode == 3 or "status" in args:
            raise SyncError("飞书身份不可用，请检查 lark-cli auth status 并完成配置和授权")
        raise SyncError(f"飞书 {args[1]} 失败，请检查网络、文档权限及版本冲突")
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        raise SyncError("飞书响应无法解析") from None
    if "status" in args:
        if not payload.get("identities", {}).get("user", {}).get("available"):
            raise SyncError("缺少飞书用户授权，请执行 lark-cli auth login --domain docs")
        return
    if not isinstance(payload, dict) or payload.get("ok") is not True or payload.get("identity") != "user":
        raise SyncError("飞书请求未成功或身份不符")
    data = payload.get("data")
    if "--dry-run" in args:
        target = args[args.index("--doc")+1].rsplit("/", 1)[1]
        revision = int(args[args.index("--revision-id")+1])
        calls = data.get("api", [])
        command = args[args.index("--command")+1]
        if command == "append":
            anchor = "-1"
        elif command == "block_insert_after" and args[args.index("--block-id")+1] == "0":
            anchor = "0"
        else:
            raise SyncError("只允许文末追加或在开头插入复核记录")
        if (payload.get("dry_run") is not True or data.get("document_id") != target or len(calls) != 1
                or calls[0].get("method") != "PUT" or calls[0].get("body") != dict(
                    block_id=anchor, command="block_insert_after", content=body, format="markdown",
                    revision_id=revision)):
            raise SyncError("飞书预览与预期追加请求不符")
        return
    if not isinstance(data, dict) or not isinstance(data.get("document"), dict):
        raise SyncError("飞书文档响应不完整")
    return data


def fetch(target):
    data = invoke("docs", "+fetch", "--as", "user", "--doc", target, "--doc-format", "markdown")
    doc = data["document"]
    if (doc.get("document_id") != target.rsplit("/", 1)[1]
            or not isinstance(doc.get("content"), str) or not isinstance(doc.get("revision_id"), int)
            or any(d.get(k) for d in (data, doc) for k in ("has_more", "truncated", "is_truncated"))):
        raise SyncError("目标不匹配或正文读取不完整，已停止同步")
    return doc["content"], doc["revision_id"]


def normalize(text):
    text = re.sub(r"(?m)^\s*\|[ |:-]+\|\s*$", "", text)
    text = re.sub(r"(?m)^#{1,6}\s+", "", unescape(text))
    return re.sub(r"\s+", "", re.sub(r"\\([._+-])", r"\1", text))


def exists(entry, content):
    # Explicit references in review notes are not duplicate publications.
    count = len(re.findall(r"(?<!原条目 )" + re.escape(entry.marker) + r"(?![\w-])", content))
    if count:
        if count != 1 or normalize(entry.text) not in normalize(content):
            raise SyncError(f"{entry.marker} 已重复或正文不符，请人工核对")
        return True
    return False


def preflight(records, receipts, content):
    if len({r.marker for r in records}) != len(records):
        raise SyncError("本地飞书条目号冲突，已停止同步")
    # A pre-existing issue is only eligible for a supplement if the previously
    # published summary and its local receipt both match the exact destination.
    known = normalize(content)
    for entry in records:
        if entry.legacy:
            path = Batch.open(entry.batch).path/"feishu"/(entry.legacy+".md")
            text = path.read_text().rstrip()
            if (receipts[entry.legacy]["digest"] != digest(text)
                    or normalize(text) not in normalize(content)):
                raise SyncError(f"{entry.legacy} 原摘要与回执不符")
            known = known.replace(normalize(text), "")
        if exists(entry, content):
            known = known.replace(normalize(entry.text), "")
        elif receipts.get(entry.marker, {}).get("state") == "verified":
            raise SyncError(f"{entry.marker} 远端已核实条目缺失，请核对")
    for entry in records:
        if entry.first and not entry.legacy and not exists(entry, content):
            if re.search(re.escape(entry.bug) + r"(?![0-9])", known):
                raise SyncError(f"{entry.bug} 已有其他记录，拒绝重复建单")


def audit(entry, target, status, message):
    folder = Batch.open(entry.batch).path
    log = folder/"sync.md"
    file = folder/"feishu"/(entry.marker+".md")
    saved = now(file.stat().st_mtime_ns)
    history = log.read_text() if log.exists() else ""
    prefix = f"{entry.marker}｜{entry.batch}｜{entry.kind}｜"
    attempts = sum("｜待同步｜" in section.split("\n\n", 1)[0] for section in history.split(prefix)[1:])
    attempts += int(status == "待同步")
    with log.open("a") as out:
        out.write(f"\n{entry.marker}｜{entry.batch}｜{entry.kind}｜{entry.eid or entry.bug or entry.batch}｜"
                  f"{target.rsplit('/',1)[-1]}  \n"
                  f"{saved}｜report.md 定位 {entry.source}｜feishu/{file.name}  \n"
                  f"SHA-256 {digest(entry.text)}｜{status}｜{now()}｜{attempts} 次  \n"
                  f"文档内检索 {entry.marker}｜{message}｜归档程序，人工负责人待确认\n")
    log.chmod(0o600)


def receipts_for(target):
    return root() / f".feishu-receipts-{digest(target)}.json"


def legacy_ids(receipts):
    return {k for k,v in receipts.items() if v["state"] == "verified"
            and re.fullmatch(r"REC-B-\d{8}-\d+-E\d+-T0[34]", k)}


def records_for(version, receipts):
    # Recheck approved historical corrections without ever publishing arbitrary
    # local report text or copying those corrections into a different document.
    for key, receipt in receipts.items():
        if receipt.get("review_version") != version:
            continue
        match = re.fullmatch(r"REC-(B-[0-9]{8}-[0-9]{2,})-[0-9]{4,}", key)
        if not match or receipt["state"] != "verified":
            raise SyncError("复核条目尚未核实，请查阅 T08")
        batch = Batch.open(match[1])
        text = (batch.path/"feishu"/f"{key}.md").read_text().rstrip()
        if receipt["digest"] != digest(text):
            raise SyncError(f"{key} 复核条目已变化，禁止覆盖")
        yield Entry(receipt["bug"], match[1], key, text, receipt["kind"], source=key)
    yield from entries(version, legacy_ids(receipts))


def publish(target, version, retry=False):
    """A durable intent precedes each write. Never blindly replay an ambiguous append."""
    file = receipts_for(target)
    receipts = read(file, {})
    records = list(records_for(version, receipts))
    verified = appended = 0
    item = None
    try:
        for item in records:
            path = Batch.open(item.batch).path / "feishu"
            path.mkdir(exist_ok=True)
            export = path / f"{item.marker}.md"
            if export.exists() and export.read_text().rstrip() != item.text:
                raise SyncError(f"{item.marker} 本地条目正文不符，禁止覆盖")
            if not export.exists():
                export.write_text(item.text + "\n")
        item = None
        if records:
            invoke("auth", "status", "--json")
            content, revision = fetch(target)
            preflight(records, receipts, content)
        for item in records:
            prior = receipts.get(item.marker)
            if exists(item, content):
                if prior is None or prior["state"] != "verified":
                    audit(item, target, "已核实", f"回读一致，文档版本 {revision}")
            else:
                if prior and (prior["state"] == "verified" or not retry or prior["digest"] != digest(item.text)):
                    raise SyncError(f"{item.marker} 远端缺失或上次写入结果未确认，请核对后处理")
                args = ("docs", "+update", "--as", "user", "--doc", target, "--command", "append",
                        "--doc-format", "markdown", "--content", "-", "--revision-id", str(revision))
                invoke(*args, "--dry-run", body=item.text)
                receipts[item.marker] = dict(state="pending", digest=digest(item.text), at=now())
                save(file, receipts)
                audit(item, target, "待同步", "已准备追加，等待回读")
                error = None
                try:
                    response = invoke(*args, body=item.text)
                    if response.get("result") != "success":
                        error = "飞书报告部分写入或失败"
                except SyncError as exc:
                    error = str(exc)
                for delay in (0, 1, 2):
                    if delay:
                        time.sleep(delay)
                    content, revision = fetch(target)
                    if exists(item, content):
                        break
                else:
                    raise SyncError(f"{item.marker} {error or '追加后未读到完整正文'}，结果未确认，禁止盲目重发")
                appended += 1
                audit(item, target, "已核实", f"追加后回读一致，文档版本 {revision}")
            if not prior or prior["state"] != "verified":
                receipts[item.marker] = dict(state="verified", digest=digest(item.text), revision=revision, at=now())
                save(file, receipts)
            verified += 1
        return dict(verified=verified, appended=appended, bugs=len({r.bug for r in records if r.bug}))
    except SyncError as exc:
        for record in ([item] if item else records):
            state = receipts.get(record.marker, {}).get("state")
            if item or state != "verified":
                audit(record, target, "结果未知" if state == "pending" else "失败", f"同步未完成 · {exc}")
        raise


def setting(version, target, enable=None):
    file = root() / ".feishu-auto.json"
    enabled = read(file, {})
    if enable is not None:
        if enable:
            enabled[version] = digest(target)
        else:
            enabled.pop(version, None)
        save(file, enabled)
        file.chmod(0o600)
    return bool(target and enabled.get(version) == digest(target))


def run(version, target, retry=False):
    path = root() / ".feishu-status.json"
    statuses = read(path, {})
    try:
        result = publish(target, version, retry)
    except Exception as exc:
        # Keep CLI stderr, remote content and credentials out of reports.
        message = str(exc) if isinstance(exc, SyncError) else f"本地记录或 CLI 响应异常（{type(exc).__name__}）"
        statuses[version] = dict(at=now(), target=digest(target), ok=False, error=message)
        save(path, statuses)
        raise SyncError(f"飞书同步失败，{message}。本地台账已保留。") from None
    statuses[version] = dict(at=now(), target=digest(target), ok=True, **result)
    save(path, statuses)
    return result


def auto_sync(versions):
    for version in sorted(set(versions)):
        try:
            target = read(root()/".feishu-targets.json", {}).get(version)
            if setting(version, target):
                run(version, document(target))
        except Exception as exc:
            detail = str(exc) if isinstance(exc, SyncError) else type(exc).__name__
            print(f"[WARN] {version} 飞书同步未完成，{detail} 请检查 rocos-test feishu {version} --sync",
                  file=sys.stderr)


def document(target):
    if not target or not urlsplit(destination(target)).path.startswith("/docx/"):
        raise SyncError("同步需要指定可编辑的飞书新版文档链接（/docx/）")
    return destination(target)


def command(args):
    from .feishu import configure
    info = configure(args.version, args.target, args.prompt, args.clear)
    version, target = args.version, info["target"]
    if args.preview:
        for entry in records_for(version, read(receipts_for(target), {}) if target else {}):
            print(entry.text, end="\n\n")
        return
    if args.enable_auto:
        setting(version, document(target), True)
    elif args.disable_auto:
        setting(version, target, False)
    if args.sync or args.enable_auto or args.retry_unverified:
        info.update(run(version, document(target), args.retry_unverified))
        info["uploaded"] = bool(info["appended"])
    info["auto"] = setting(version, target)
    last = read(root()/".feishu-status.json", {}).get(version)
    if target and last and last["target"] == digest(target):
        info["last_sync"] = last
    print(json.dumps(info, ensure_ascii=False))
