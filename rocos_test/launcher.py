"""One isolated, foreground-owned MuJoCo stack per checkout."""
from contextlib import contextmanager
from datetime import datetime
import fcntl
import os
import platform
import re
import signal
import sys
from pathlib import Path
import shutil
import socket
import subprocess
import time

import yaml

from . import compatibility
from .client import Controller
from .records import save
from .provenance import digest, fingerprint, git_info, loaded_libraries

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
LOCAL = "127.0.0.1"


def config():
    return yaml.safe_load((ROOT / "config/environment.yaml").read_text())


@contextmanager
def exclusive():
    RESULTS.mkdir(exist_ok=True)
    with (RESULTS / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Stack:
    def __init__(self, trace=True, viz=True):
        self.cfg = config()
        self.trace = trace
        self.viz = viz
        self.children = {}
        self.repos = {name: (ROOT / self.cfg[name]).resolve() for name in ("app", "simulator", "viz")}
        self.repos["test"] = ROOT
        self.repos.update(app_shm=self.repos["app"] / "3rdparty/rocos-shm",
                          simulator_shm=self.repos["simulator"] / "third_party/rocos-shm",
                          pin_ik=self.repos["app"] / "3rdparty/pin_ik")
        self.compat = {"ready": False, "reference": yaml.safe_load((ROOT / "config/baseline.yaml").read_text())}
        build = self.cfg["trace_build" if trace else "normal_build"]
        self.app = self.repos["app"] / build / "bin/rocosAppMain"
        self.sim = self.repos["simulator"] / "build/headless/bin/rocos_mujoco_sim"
        self.recorder = ROOT / "build/shm_recorder"
        self.client = Controller(self.cfg)
        self.run = RESULTS / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.data = self.run / "data"
        self.settings = self.run / "configuration"
        self.logs = self.run / "logs"
        self.master_id = self.cfg["master_id"]
        self.shared = Path(f"/dev/shm/ecm_v2_{self.master_id}")
        self.ipc = {}
        self.case = "up"
        self.interrupted = None
        self.supervisor = None
        self.exits = {}
        names = [f"{prefix}_v2_{self.master_id}" for prefix in ("ecm", "pd_input", "pd_output")]
        names += [f"sem.sync_v2_{self.master_id}_{slot}" for slot in range(10)]
        self.ipc_paths = [self.shared.parent / name for name in names]

    def interrupted_by(self, signum, _frame):
        self.interrupted = signal.Signals(signum).name

    def check_cancelled(self):
        if self.supervisor and os.getppid() != self.supervisor:
            raise InterruptedError("Launcher exited unexpectedly")
        if self.interrupted:
            if self.interrupted == "SIGINT" and self.case == "up" and (self.run / "initial.json").exists():
                raise KeyboardInterrupt
            raise InterruptedError(f"Interrupted by {self.interrupted}")

    def inventory(self):
        model = self.repos["app"] / "config/robots/talon"
        paths = [model / name for name in ("robot.urdf", "robot.yaml", "hardware.yaml")]
        paths += sorted((model / "mjcf").glob("*.xml")) + sorted((model / "meshes").glob("*"))
        paths += [self.repos["app"] / "config/devices/talon_001/device.yaml", ROOT / "config/talon/app.yaml"]
        repos = {}
        for name, path in self.repos.items():
            if name == "viz" and not self.viz:
                continue
            if (path / ".git").exists() and shutil.which("git"):
                repos[name] = git_info(path)
        self.compat["differences"] = compatibility.differences(self.compat["reference"], repos)
        for name in ("app_shm", "simulator_shm"):
            if name in repos:
                base = self.repos[name] / "include"
                repos[name]["headers"] = {str(p.relative_to(base)): digest(p)
                                          for p in sorted(base.rglob("*")) if p.is_file()}
        if repos.get("app_shm", {}).get("headers") != repos.get("simulator_shm", {}).get("headers"):
            self.compat["differences"].append("App 与仿真器的 SHM 头文件不同，需核对布局")
        binaries = {"app": self.app, "mujoco": self.sim, "recorder": self.recorder}
        if self.viz and shutil.which("node"):
            binaries["viz"] = Path(shutil.which("node"))
        version = self.app.parents[1] / "ver.h"
        match = re.search(r'#define\s+ROCOS_APP_VERSION\s+"([^"]+)"', version.read_text()) if version.exists() else None
        return dict(build_version=match[1] if match else "unknown", node=platform.node(),
                    repos=repos, environment=self.cfg, system=platform.platform(), python=sys.version,
                    trace=self.trace, viz=self.viz, reference=self.compat["reference"],
                    differences=self.compat["differences"],
                    inputs={str(p): digest(p) for p in paths if p.is_file()},
                    executables={k: fingerprint(p) for k, p in binaries.items() if p.is_file()})

    def doctor(self):
        if not isinstance(self.master_id, int) or self.master_id <= 1:
            raise ValueError("请使用独立的仿真主站 ID，保留 0 和 1")
        box = self.cfg["blackbox"]
        if any(not 0 <= box[k] <= 3600 for k in ("before_s", "after_s")) or not (
                0 < box["overrun_us"] <= 3600000000 and box["max_output_mib"] > 0):
            raise ValueError("Invalid blackbox configuration")
        if self.cfg["stale_us"] <= 0:
            raise ValueError("Invalid heartbeat threshold")
        for exe in (self.app, self.sim, self.recorder):
            if not os.access(exe, os.X_OK):
                raise FileNotFoundError(exe)
        if self.viz and not (self.repos["viz"] / "node_modules/vite/bin/vite.js").exists():
            raise RuntimeError("请先在 rocos-viz 执行 npm ci")
        for command in ("git", "fuser", "stdbuf", *(["node"] if self.viz else [])):
            if not shutil.which(command):
                raise FileNotFoundError(command)
        for path in self.ipc_paths:
            if os.path.lexists(path):
                raise RuntimeError(f"仿真主站 IPC 已存在，保留原对象并拒绝启动: {path}")
        if self.cfg["period_us"] != 1000 or self.cfg["timeout_s"] <= 0:
            raise ValueError("Talon requires 1000 μs and a positive timeout")
        if shutil.disk_usage(ROOT).free < 64 * 1024**2:
            raise RuntimeError("Less than 64 MiB free for startup")
        for path in [self.repos["app"] / "config/robots/talon" / name
                     for name in ("mjcf/scene.xml", "hardware.yaml", "robot.yaml", "robot.urdf")]:
            if not path.is_file():
                raise FileNotFoundError(path)
        for name, path in self.repos.items():
            if (name != "viz" or self.viz) and not (path / ".git").exists():
                raise RuntimeError(f"Missing checkout: {name}")
        if not all((self.repos[name] / "include").is_dir() for name in ("app_shm", "simulator_shm")):
            raise RuntimeError("Missing SHM include directory")
        self.axes = compatibility.model_checks(self.repos["app"] / "config/robots/talon",
                                                yaml.safe_load((ROOT / "config/talon/app.yaml").read_text()),
                                                self.cfg["period_us"])
        cache = self.app.parents[1] / "CMakeCache.txt"
        if cache.exists():
            expected = "ON" if self.trace else "OFF"
            if f"ROCOS_ENABLE_TRACE:BOOL={expected}" not in cache.read_text().splitlines():
                raise RuntimeError(f"Expected ROCOS_ENABLE_TRACE={expected} in {cache}")
        ports = [self.cfg["control_port"], self.cfg["diagnostics_port"]]
        if self.viz:
            ports.append(self.cfg["viz_port"])
        if len(set(ports)) != len(ports):
            raise ValueError("端口配置重复")
        for port in ports:
            if not isinstance(port, int) or not 1 <= port <= 65535:
                raise ValueError(f"Invalid port {port}")
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind((LOCAL, port))

    def prepare(self):
        for directory in (self.logs, self.data, self.run / "home", self.settings / "scripts",
                          self.settings / "tools"):
            directory.mkdir(parents=True)
        appdir = self.repos["app"]
        files = appdir / "config"
        model = files / "robots/talon"
        app = yaml.safe_load((ROOT / "config/talon/app.yaml").read_text())
        for key in ("robot_config", "device_config"):
            app[key] = str(files / app[key])
        app.update(http_port=self.client.control, web_root=str(appdir / "web"))
        app["diagnostics"]["port"] = self.client.diagnostics
        period = self.cfg["period_us"]
        docs = {
            "app": app,
            "user": {"robot": {"ecat_id": self.master_id, "master_type": "mujoco",
                               "master_config": "master.yaml"}},
            "master": {"master": {"id": self.master_id, "cycle": period, "state": "op"}},
            "mujoco": {"model": str(model / "mjcf/scene.xml"),
                       "hardware_config": str(model / "hardware.yaml"),
                       "ecat_id": self.master_id, "cycle_time_us": period,
                       "duration_sec": -1, "visualize": False},
        }
        for name, document in docs.items():
            (self.settings / f"{name}.yaml").write_text(yaml.safe_dump(document, sort_keys=False))
        shutil.copy(model / "hardware.yaml", self.settings)
        self.manifest = {**self.inventory(), "run_id": self.run.name, "case": self.case,
                         "format": 3, "started_ns": self.started_ns, "worker_pid": os.getpid(),
                         "libraries": {}, "pids": {}, "commands": {}, "blackbox": self.cfg["blackbox"]}
        save(self.run / "compatibility.json", self.compat)
        for name, expected in self.manifest["inputs"].items():
            path = Path(name)
            target = self.run / "inputs" / (path.relative_to(files) if path.is_relative_to(files) else Path("app.yaml"))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            if digest(target) != expected:
                raise RuntimeError(f"Changed input: {name}")
        save(self.run / "manifest.json", self.manifest)

    def launch(self, name, args, cwd=None, **env):
        self.check_cancelled()
        environment = {**os.environ, **env}
        for key in ("ROCOS_TRACE_DIR", "ROCOS_SERVO_TRACE_DIR", "ROCOS_SERVO_TIMING_TRACE"):
            if key not in env:
                environment.pop(key, None)
        with (self.logs / f"{name}.log").open("w") as output:
            self.children[name] = subprocess.Popen(
                args, cwd=cwd or self.run, env=environment, stdout=output,
                stderr=subprocess.STDOUT, start_new_session=True)

        self.manifest["commands"][name] = list(map(str, args))
        self.manifest["pids"][name] = self.children[name].pid
        save(self.run / "manifest.json", self.manifest)

    def check(self):
        self.check_cancelled()
        for name, process in self.children.items():
            if process.poll() is not None:
                raise RuntimeError(f"{name} exited ({process.returncode}), see {self.logs}/{name}.log")
        used = sum(path.stat().st_size for path in self.data.rglob("*") if path.is_file())
        if shutil.disk_usage(self.run).free < 32 * 1024**2:
            raise RuntimeError("Recording stopped: less than 32 MiB free")
        if used > self.cfg["blackbox"]["max_output_mib"] * 1024**2:
            raise RuntimeError("Recording limit exceeded")

    def wait(self, label, condition):
        deadline = time.monotonic() + self.cfg["timeout_s"]
        last = None
        while time.monotonic() < deadline:
            self.check()
            try:
                if condition():
                    return
            except (OSError, ValueError, KeyError) as exc:
                last = exc
            time.sleep(0.05)
        raise TimeoutError(f"Timeout waiting for {label}: {last}")

    def verify_owner(self):
        self.check()
        for port in (self.client.control, self.client.diagnostics):
            owners = subprocess.run(["fuser", "-n", "tcp", str(port)], capture_output=True, text=True)
            if owners.stdout.split() != [str(self.children["app"].pid)]:
                raise RuntimeError(f"Unexpected listener on port {port}")
        if self.shared.stat().st_ino != self.ipc[self.shared]:
            raise RuntimeError("Simulator shared memory changed")
        for name in ("mujoco", "app", "recorder"):
            maps = Path(f"/proc/{self.children[name].pid}/maps").read_text().splitlines()
            if not any(row.endswith(" " + str(self.shared)) and int(row.split()[4]) == self.ipc[self.shared]
                       for row in maps):
                raise RuntimeError(f"{name} is not mapped to this simulation master")

    def remember_ipc(self):
        proc = self.children["mujoco"]
        try:
            maps = Path(f"/proc/{proc.pid}/maps").read_text().splitlines()
            inodes = {int(row.split()[4]) for row in maps if "/dev/shm/" in row}
            for path in self.ipc_paths:
                if path.exists() and (inode := path.stat().st_ino) in inodes:
                    self.ipc.setdefault(path, inode)
        except (FileNotFoundError, ProcessLookupError):
            pass

    def start(self):
        self.started_ns = time.time_ns()
        self.run.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.doctor()
        self.prepare()
        print(self.run, flush=True)
        self.check_cancelled()
        command = [self.app, f"--config={self.settings}/app.yaml"]
        with (self.logs / "check.log").open("w") as output:
            env = {**os.environ, "HOME": str(self.run / "home")}
            env.pop("ROCOS_TRACE_DIR", None)
            subprocess.run([*command, "--check_config"], cwd=self.run, check=True, timeout=20,
                           env=env, stdout=output, stderr=subprocess.STDOUT)
        self.launch("mujoco", ["stdbuf", "-oL", "-eL", self.sim, "--config", self.settings / "mujoco.yaml"])
        self.wait("MuJoCo", lambda: "Simulation running" in (self.logs / "mujoco.log").read_text())
        self.remember_ipc()
        if self.shared not in self.ipc:
            raise RuntimeError("Cannot confirm simulator shared memory ownership")
        self.launch("recorder", [self.recorder, str(self.master_id), str(self.cfg["stale_us"])],
                    cwd=self.data)
        self.wait("SHM", lambda: (self.data / "shm.bin").stat().st_size > 8)
        extra = {}
        if self.trace:
            box = self.cfg["blackbox"]
            extra = dict(ROCOS_TRACE_DIR=str(self.data),
                         ROCOS_TRACE_BEFORE_US=str(int(box["before_s"] * 1e6)),
                         ROCOS_TRACE_AFTER_US=str(int(box["after_s"] * 1e6)),
                         ROCOS_TRACE_OVERRUN_US=str(box["overrun_us"]))
        self.launch("app", ["stdbuf", "-oL", "-eL", *command], HOME=str(self.run / "home"), **extra)
        self.wait("App", lambda: self.client.state()["robot_state"] == "IDLE")
        self.verify_owner()
        state = self.client.state()
        if state["is_enabled"] or len(state["joint_states"]) != 7:
            raise RuntimeError("Expected disabled Talon with seven joints")
        diagnostics = self.client.call("/api/logs")
        if diagnostics.get("gap"):
            save(self.run / "diagnostics.json", diagnostics)
            raise RuntimeError(f"Diagnostics lost at startup: {diagnostics['gap']}")
        if self.trace:
            self.wait("App Trace", lambda: (self.data / "control.bin").stat().st_size >= 8)
        snapshots = self.run / "home/.local/state/rocos/config_snapshots"
        effective = next(snapshots.glob("*/effective.yaml"))
        robot = yaml.safe_load(effective.read_text())["robot"]
        if robot["master_type"] != "mujoco" or robot["ecat_id"] != self.master_id:
            raise RuntimeError("Unexpected master in effective.yaml")
        shutil.copy(effective, self.settings)
        info = self.client.call("/api/robot/info")
        self.manifest["controller"] = info["controller"]
        save(self.run / "info.json", info)
        compatibility.runtime(self, yaml.safe_load(effective.read_text()), info, state)
        save(self.run / "manifest.json", self.manifest)
        save(self.run / "initial.json", state)
        if self.viz:
            port = self.cfg["viz_port"]
            self.launch("viz", ["node", "node_modules/vite/bin/vite.js", "--host", LOCAL, "--strictPort"],
                        cwd=self.repos["viz"], BROWSER="none", ROBOT_HOST=LOCAL,
                        ROBOT_PORT=str(self.client.control), DIAGNOSTICS_PORT=str(self.client.diagnostics),
                        VITE_PORT=str(port))
            self.wait("Viz", lambda: b"html" in self.client.read(port, "/") and
                      self.client.call("/api/robot/state", port=port) and
                      self.client.call("/api/logs", port=port))
            print(f"http://{LOCAL}:{port}/#/settings?tab=connection → {LOCAL}:{self.client.control}", flush=True)
        self.check()
        for name, proc in self.children.items():
            if digest(Path(f"/proc/{proc.pid}/exe")) != self.manifest["executables"][name]["sha256"]:
                raise RuntimeError(f"Executable changed while launching {name}")
            self.manifest["libraries"][name] = loaded_libraries(proc.pid)
        lib = self.manifest["libraries"]["app"]["librobot.so"]
        if (b"ROCOS_TRACE_DIR" in Path(lib["path"]).read_bytes()) != self.trace:
            raise RuntimeError("Actual librobot trace mode differs from requested build")
        if any(digest(Path(p)) != sha for p, sha in self.manifest["inputs"].items()):
            raise RuntimeError("Model changed during startup")
        self.manifest["configuration"] = {p.name: digest(p) for p in self.settings.glob("*.yaml")}
        save(self.run / "manifest.json", self.manifest)

    def stop(self):
        errors = []
        # A stopped fault-injection target must resume before App shutdown.
        sim = self.children.get("mujoco")
        if sim and sim.poll() is None:
            sim.send_signal(signal.SIGCONT)
            self.remember_ipc()
        for name, process in reversed(self.children.items()):
            try:
                early = process.poll() is not None
                if not early:
                    # Each launch starts its own session. Include Vite's esbuild helper.
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait(timeout=3)
                        errors.append(f"{name}: shutdown timeout")
                self.exits[name] = process.returncode
                allowed = (0,) if name in ("app", "recorder") else (0, -signal.SIGTERM)
                if name == "viz":
                    allowed += (128 + signal.SIGTERM,)  # Vite handles SIGTERM with process.exit(143)
                if early or process.returncode not in allowed:
                    errors.append(f"{name}: unexpected exit {process.returncode}")
            except (OSError, subprocess.TimeoutExpired) as exc:
                errors.append(f"{name}: {exc}")
        try:
            owned = [p for p, ino in self.ipc.items() if p.exists() and p.stat().st_ino == ino]
            if owned:
                probe = subprocess.run(["fuser", *owned], capture_output=True, timeout=5)
                if probe.returncode != 1 or probe.stderr:
                    errors.append("Cannot release IPC safely: " + probe.stderr.decode(errors="replace"))
                else:
                    for path in owned:
                        if path.exists() and path.stat().st_ino == self.ipc[path]:
                            path.unlink()
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"IPC cleanup: {exc}")
        if hasattr(self, "manifest"):
            self.manifest.update(ended_ns=time.time_ns(), exits=self.exits, cleanup_errors=errors)
            save(self.run / "manifest.json", self.manifest)
        return errors
