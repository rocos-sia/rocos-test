"""Non-destructive preflight. Launch uses the same checks as the CLI."""
import json
import os
import platform
from pathlib import Path
from shlex import quote
import shutil
import socket
import subprocess
import sys

import yaml

from . import compatibility, contract
from .environment import ROOT, REPOS, branch, git, reports
from .provenance import digest

LOCK = ROOT / "config/versions.lock.yaml"
BOOT = "bash scripts/bootstrap.sh"
PLATFORM = "仅支持 Linux x86_64 和可用的 /proc、/dev/shm。其他平台只能尝试可移植的离线检查。"


def cache_values(path):
    values = {}
    for line in path.read_text().splitlines():
        if not line.startswith(("#", "//")) and ":" in line and "=" in line:
            values[line.split(":", 1)[0]] = line.split("=", 1)[1]
    return values


def versions(stack):
    model = stack.repos["app"] / "config/robots/talon"
    lock = yaml.safe_load(LOCK.read_text())
    files = {name: model / name for name in lock["model"]}
    files.update(app_cache=stack.app.parents[1] / "CMakeCache.txt",
                 simulator_cache=stack.sim.parents[1] / "CMakeCache.txt",
                 recorder_cache=stack.recorder.parent / "CMakeCache.txt")
    result = dict(lock_sha256=digest(LOCK), pyyaml=yaml.__version__)
    if stack.viz:
        files["viz_lock"] = stack.repos["viz"] / "package-lock.json"
        if shutil.which("node"):
            result["node"] = subprocess.check_output(["node", "-v"], text=True, timeout=5).strip()
    result["sha256"] = {name: digest(path) for name, path in files.items() if path.is_file()}
    return result


def check_browser(viz):
    # Match viz.cjs exactly. Open and close an empty, isolated headless browser.
    probe = """const {chromium}=require(require.resolve('playwright',{paths:[process.argv[1]]}));
    chromium.launch({channel:'chrome',headless:true,timeout:10000}).then(async b=>{
      console.log(b.version()); await b.close();
    }).catch(e=>{console.error(e.message); process.exitCode=1;});"""
    done = subprocess.run(["node", "-e", probe, str(viz)], capture_output=True, text=True, timeout=18)
    if done.returncode:
        raise ValueError(done.stderr.strip()[:280] or "Chrome launch failed")
    return done.stdout.strip()


def doctor_report(stack=None, *, trace=True, viz=True, browser=True):
    checks = []
    def add(key, passed, actual, expected, fix="", warn=False):
        checks.append(dict(id=key, status="PASS" if passed else "WARN" if warn else "FAIL",
                           actual=str(actual), expected=str(expected), fix="" if passed else fix))

    def probe(key, action, expected, fix, warn=False):
        try:
            actual = action()
            add(key, True, actual, expected)
            return actual
        except Exception as exc:
            add(key, False, f"{type(exc).__name__}: {exc}", expected, fix, warn)

    def finish():
        counts = {s: sum(row["status"] == s for row in checks) for s in ("PASS","WARN","FAIL")}
        return dict(ready=not counts["FAIL"], counts=counts, checks=checks,
                    profile=dict(trace=trace, viz=viz, browser=viz and browser))

    if stack is not None:
        trace, viz = stack.trace, stack.viz
    supported = sys.platform == "linux" and platform.machine().lower() in ("x86_64", "amd64")
    add("platform", supported, f"{sys.platform} {platform.machine()}", "Linux x86_64", PLATFORM)
    if not supported:
        return finish()
    for path, mode in (("/proc/self", os.R_OK), ("/dev/shm", os.R_OK | os.W_OK)):
        add(path, Path(path).is_dir() and os.access(path, mode | os.X_OK), path, "accessible", PLATFORM)
    setup = BOOT if viz else BOOT + " --no-viz"
    for cmd, package in [("git","git"), ("fuser","psmisc"), ("stdbuf","coreutils")]:
        exe = shutil.which(cmd)
        add("command."+cmd, bool(exe), exe or cmd, cmd, f"sudo apt-get install {package}")
    lark = shutil.which("lark-cli")
    add("command.lark-cli", bool(lark), lark or "未检测到 lark-cli", "飞书可选依赖",
        "本地归档不受影响。可用 rocos-test feishu <版本> --prompt 登记目标。", warn=True)
    add("python", sys.version_info >= (3,10), platform.python_version(), ">=3.10", setup)
    add("pyyaml", tuple(map(int, yaml.__version__.split(".")[:2])) >= (5,4), yaml.__version__, ">=5.4", setup)
    for key, resolver in (("results", lambda: ROOT / "results"), ("reports", reports)):
        def disk():
            path = resolver()
            base = next(p for p in (path, *path.parents) if os.path.lexists(p))
            if not base.is_dir() or not os.access(base, os.W_OK | os.X_OK):
                raise PermissionError(f"{path} via {base}")
            free = shutil.disk_usage(base).free // 1024**2
            if free < 64:
                raise ValueError(f"{path}: {free} MiB")
            return f"{path} ({free} MiB free)"
        probe(key, disk, "writable, >=64 MiB", 'export ROCOS_TEST_REPORTS="$HOME/.local/state/rocos-test/reports"'
              if key == "reports" else "df -h .")
    lock = probe("versions", read_lock, LOCK, "git status -- config/versions.lock.yaml")
    info = probe("contract", contract.source, contract.SNAPSHOT, "python3 -m rocos_test.contract")
    if info and lock:
        add("contract.hash", info["sha256"] == lock["snapshot_sha256"], info["sha256"],
            lock["snapshot_sha256"], "python3 -m rocos_test.contract", warn=True)
        if info["status"] == "CONTRACT_DRIFT":
            add("contract.drift", False, info["differences"], "aligned", "python3 -m rocos_test.contract", True)
    if stack is None:
        from .launcher import Stack
        try:
            stack = Stack(trace=trace, viz=viz)
        except Exception as exc:
            add("configuration", False, exc, "valid YAML", "python3 -m rocos_test.environment")
            return finish()
    cfg = stack.cfg
    box = cfg["blackbox"]
    add("master_id", type(stack.master_id) is int and stack.master_id > 1, stack.master_id,
        "isolated master ID > 1", "cat config/environment.yaml")
    add("timing", cfg["period_us"] == 1000 and min(cfg["timeout_s"], cfg["stale_us"]) > 0,
        (cfg["period_us"], cfg["timeout_s"], cfg["stale_us"]), "1000 us, positive timeouts", "cat config/environment.yaml")
    add("blackbox", all(0 <= box[k] <= 3600 for k in ("before_s","after_s")) and
        0 < box["overrun_us"] <= 3600000000 and box["max_output_mib"] > 0, box, "valid windows and limits",
        "cat config/environment.yaml")
    add("builds", cfg["trace_build"] != cfg["normal_build"], (cfg["trace_build"],cfg["normal_build"]),
        "different build paths", "unset ROCOS_APP_TRACE_BUILD ROCOS_APP_NORMAL_BUILD")
    for key, path in stack.repos.items():
        if key == "viz" and not viz:
            continue
        ref = branch(path)
        fix = setup + " --clone" if key in REPOS and not path.exists() else f"git -C {quote(str(path))} status -sb"
        add("repo."+key, ref not in ("missing","unreadable") and (key not in REPOS or ref == "v3"),
            f"{path} [{ref}]", "v3" if key in REPOS else "Git checkout", fix if key in REPOS else setup)
        if ref in ("missing","unreadable"):
            continue
        if lock and key in lock["repos"]:
            sha = probe("commit."+key, lambda: git(path,"rev-parse","HEAD"), path, fix)
            add("reference."+key, sha == lock["repos"][key], sha, lock["repos"][key], fix, True)
        if key in REPOS or key == "test":
            changes = probe("status."+key, lambda: git(path, "status", "--porcelain"), path, fix)
            add("clean."+key, changes == "", path, "clean worktree", fix, True)
        else:
            parent = stack.repos["simulator" if key == "simulator_shm" else "app"]
            def pinned():
                expected = git(parent, "rev-parse", "HEAD:" + str(path.relative_to(parent)))
                if git(path,"rev-parse","HEAD") != expected:
                    raise ValueError(f"{path} expected gitlink {expected}")
                return path
            probe("submodule."+key, pinned, "parent gitlink", setup)
        if key.endswith("_shm"):
            add("headers."+key, (path/"include").is_dir(), path/"include", "directory", setup)
    for key, exe, repo, flags in (
            ("app",stack.app,"app",{"ROCOS_ENABLE_TRACE":"ON" if trace else "OFF"}),
            ("simulator",stack.sim,"simulator",{"ROCOS_MUJOCO_ENABLE_VISUALIZATION":"OFF"}),
            ("recorder",stack.recorder,"test",{"ROCOS_APP":stack.repos["app"]})):
        fix = setup if key != "recorder" else (
            f'cmake -S . -B build -DROCOS_APP={quote(str(stack.repos["app"]))} && cmake --build build')
        add("executable."+key, exe.is_file() and os.access(exe,os.X_OK), exe, "executable", fix)
        cache = (exe.parent if key=="recorder" else exe.parents[1]) / "CMakeCache.txt"
        def build():
            values = cache_values(cache)
            for name, expected in {"CMAKE_HOME_DIRECTORY":stack.repos[repo], **flags}.items():
                value = values.get(name)
                if not value or (Path(value).resolve() if isinstance(expected,Path) else value) != expected:
                    raise ValueError(f"{cache} {name}={value}, expected {expected}")
            return f"{cache} {flags}"
        probe("cache."+key, build, f"{stack.repos[repo]} {flags}", fix)
    model = stack.repos["app"] / "config/robots/talon"
    def axes():
        stack.axes = compatibility.model_checks(model, yaml.safe_load((ROOT/"config/talon/app.yaml").read_text()),
                                                cfg["period_us"])
        return model
    probe("model", axes, "Talon 7 axes, limits, cycle", f"git -C {quote(str(stack.repos['app']))} status -sb")
    if lock:
        actual = probe("fingerprints", lambda: versions(stack), LOCK, setup)
        if actual:
            for name, expected in lock["model"].items():
                add("model."+name, actual["sha256"].get(name) == expected, model/name, expected,
                    f"git -C {quote(str(stack.repos['app']))} diff -- config/robots/talon", True)
    if viz:
        folder = stack.repos["viz"]
        install = f"(cd {quote(str(folder))} && npm ci)"
        def node_version():
            node = subprocess.check_output(["node", "-v"], text=True, timeout=5).strip()
            version = tuple(map(int, node.lstrip("v").split(".")[:2]))
            if not ((20,19) <= version < (21,0) or version >= (22,12)):
                raise ValueError(node)
            return f"{shutil.which('node')} {node}"
        probe("command.node", node_version, "^20.19.0 || >=22.12.0", "node -v")
        vite = folder / "node_modules/vite/bin/vite.js"
        add("vite", vite.is_file(), vite, "Vite installed", install)
        if lock and (folder/"package-lock.json").is_file():
            sha = digest(folder/"package-lock.json")
            add("viz.lock", sha == lock["runtime"]["viz_lock_sha256"], sha,
                lock["runtime"]["viz_lock_sha256"], install, True)
        if browser:
            probe("browser", lambda: check_browser(folder), f"Playwright + Chrome via {folder}",
                  install + " && google-chrome --version")
    occupied = [str(p) for p in stack.ipc_paths if os.path.lexists(p)]
    add("ipc", not occupied, occupied or stack.shared, "no existing IPC", "fuser -v " + " ".join(occupied))
    ports = [cfg["control_port"], cfg["diagnostics_port"]] + ([cfg["viz_port"]] if viz else [])
    add("ports.unique", len(set(ports)) == len(ports), ports, "distinct ports", "cat config/environment.yaml")
    for port in ports:
        def bind():
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError(f"Invalid port {port}")
            with socket.socket() as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1",port))
            return f"127.0.0.1:{port}"
        probe(f"port.{port}", bind, f"127.0.0.1:{port} free", f"fuser -v {port}/tcp")
    return finish()


def read_lock():
    lock = yaml.safe_load(LOCK.read_text())
    for key in ("repos", "model", "runtime", "snapshot_sha256", "build"):
        if not lock.get(key):
            raise ValueError(f"Missing {key} in {LOCK}")
    if not isinstance(lock["repos"], dict) or not isinstance(lock["model"], dict) or (
            "viz_lock_sha256" not in lock["runtime"]):
        raise ValueError(f"Invalid versions in {LOCK}")
    return lock


def output(args):
    try:
        report = doctor_report(trace=not args.normal, viz=not args.no_viz)
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        report = dict(ready=False, counts=dict(PASS=0, WARN=0, FAIL=1), checks=[
            dict(id="configuration", status="FAIL", actual=str(exc), expected="valid configuration",
                 fix="git status -- config")])
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for row in report["checks"]:
            print(f"[{row['status']}] {row['id']}  {row['actual']}")
            if row["fix"]:
                print("  期望", row["expected"], "\n  建议", row["fix"])
        print(" ".join(f"{k}={v}" for k,v in report["counts"].items()))
    return int(not report["ready"])
