"""Local destination selection. Registration alone never enables publishing."""
import re
import shutil
import sys
from urllib.parse import urlsplit

from .batch import root, read
from .records import save


def destination(value):
    link = re.fullmatch(r"\[[^\]]*\]\((https://[^)]+)\)", value.strip())
    url = urlsplit(link.group(1) if link else value.strip())
    if (url.scheme != "https" or not re.fullmatch(r"(?:[a-zA-Z0-9-]+\.)+(?:feishu\.cn|larksuite\.com)", url.netloc)
            or not re.fullmatch(r"/(?:docx|docs|wiki|drive/folder)/[A-Za-z0-9_-]+/?", url.path)):
        raise ValueError("请提供飞书文档、知识库节点或云空间文件夹的 HTTPS 链接")
    return f"https://{url.netloc}{url.path.rstrip('/')}"


def configure(version, target=None, prompt=False, clear=False):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]*", version):
        raise ValueError("Invalid version")
    file = root() / ".feishu-targets.json"
    targets = read(file, {})
    cli = shutil.which("lark-cli")
    if not cli:
        print("未检测到 lark-cli，飞书同步不可用。本地归档照常进行。", file=sys.stderr)
    if prompt:
        if not sys.stdin.isatty():
            raise ValueError("非交互环境请使用 --target 传入飞书链接")
        target = input("请输入飞书文档、知识库或云空间文件夹链接，直接回车保留当前设置。").strip() or None
    if target or clear:
        previous = targets.get(version)
        if clear:
            targets.pop(version, None)
        else:
            targets[version] = destination(target)
        if previous != targets.get(version):
            from .feishu_sync import setting
            setting(version, None, False)
        save(file, targets)
        file.chmod(0o600)
    current = targets.get(version)
    if not current:
        print(f"尚未指定飞书位置，可运行 rocos-test feishu {version} --prompt 手动输入链接。", file=sys.stderr)
    return dict(version=version, cli=cli, target=current, uploaded=False)
