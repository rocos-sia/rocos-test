"""Resolve the same v3 paths for Setup, CMake, doctor and live runs."""
import os
from pathlib import Path
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[1]
VARIABLES = dict(app="ROCOS_APP_DIR", simulator="ROCOS_MUJOCO_DIR", viz="ROCOS_VIZ_DIR",
                 trace_build="ROCOS_APP_TRACE_BUILD", normal_build="ROCOS_APP_NORMAL_BUILD")
REPOS = {"app": "rocos-app", "simulator": "rocos-mujoco", "viz": "rocos-viz"}


def git(path, *args):
    return subprocess.check_output(["git", "-C", path, *args], stderr=subprocess.PIPE,
                                   text=True, timeout=15).strip()


def branch(path):
    if (path / ".git").exists():
        try:
            return git(path, "branch", "--show-current") or "detached"
        except (OSError, subprocess.SubprocessError):
            return "unreadable"
    return "missing"


def merge(cfg, local, prefix=""):
    if not isinstance(local, dict):
        raise ValueError(f"Expected mapping in environment.local.yaml: {prefix}")
    for key, value in local.items():
        if key not in cfg:
            raise ValueError(f"Unknown local setting: {prefix}{key}")
        if isinstance(cfg[key], dict):
            merge(cfg[key], value, prefix + key + ".")
        elif type(value) is not type(cfg[key]) or isinstance(value, str) and not value.strip():
            raise ValueError(f"Invalid local setting: {prefix}{key}")
        else:
            cfg[key] = value


def config(root=ROOT):
    cfg = yaml.safe_load((root / "config/environment.yaml").read_text())
    local = root / "config/environment.local.yaml"
    override = yaml.safe_load(local.read_text()) if local.exists() else None
    if override is None:
        override = {}
    merge(cfg, override)
    for key, env in VARIABLES.items():
        cfg[key] = os.getenv(env) or cfg[key]
        base = root if key in REPOS else Path(cfg["app"])
        path = (base / Path(cfg[key]).expanduser()).resolve()
        # Never silently replace an explicit local choice. Prefer the configured
        # checkout if it is v3, otherwise accept a verified v3 sibling only.
        if key in REPOS and key not in override and not os.getenv(env) and branch(path) != "v3":
            for suffix in ("-v3", ""):
                other = (root.parent / (REPOS[key] + suffix)).resolve()
                if other != path and branch(other) == "v3":
                    path = other
                    break
        cfg[key] = str(path)
    return cfg


def reports():
    explicit = os.getenv("ROCOS_TEST_REPORTS")
    if explicit:
        return Path(explicit).expanduser().resolve()
    documents = Path.home() / "Documents"
    if documents.is_dir() and os.access(documents, os.W_OK | os.X_OK):
        return documents / "ROCOS测试记录"
    state = Path(os.getenv("XDG_STATE_HOME") or "~/.local/state").expanduser()
    return (state / "rocos-test/reports").resolve()


if __name__ == "__main__":
    print(config()["app"])
