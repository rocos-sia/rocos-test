"""Prepare v3 checkouts and build artifacts. Never invoke live test commands."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .doctor import cache_values
from .environment import REPOS, ROOT, branch, config, git

SUBMODULES = {
    "app": ("3rdparty/rocos-shm", "3rdparty/pinocchio", "3rdparty/pin_ik"),
    "simulator": ("third_party/rocos-shm",),
}


def run(*cmd, cwd=ROOT):
    print("+", *cmd, flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


def checkout(key, path, clone):
    if not path.exists() and clone:
        url = f"https://github.com/rocos-sia/{REPOS[key]}.git"
        run("git", "clone", "--branch", "v3", "--single-branch", url, path)
    current = branch(path)
    if current != "v3":
        raise ValueError(f"{path}: expected {REPOS[key]} branch v3, found {current}. "
                         "Use --clone for a missing directory or select another checkout.")


def init_modules(path, names):
    # Only initialize missing gitlinks. Never reset a user's submodule HEAD.
    for name in names:
        folder = path / name
        expected = git(path, "rev-parse", "HEAD:" + name)
        if git(path, "rev-parse", ":" + name) != expected:
            raise ValueError(f"Staged submodule change at {folder}")
        if not (folder / ".git").exists():
            run("git", "submodule", "update", "--init", "--", name, cwd=path)
        if git(folder, "rev-parse", "HEAD") != expected:
            raise ValueError(f"Preserving different submodule at {folder}. Expected {expected}")


def prepare(args):
    cfg = config()
    repos = {k: Path(cfg[k]) for k in REPOS if k != "viz" or not args.no_viz}
    for key, path in repos.items():
        checkout(key, path, args.clone)
    app, sim = repos["app"], repos["simulator"]
    trace, normal = Path(cfg["trace_build"]), Path(cfg["normal_build"])
    headless = sim / "build/headless"
    builds = [(sim,headless), (app,trace), (app,normal), (ROOT,ROOT/"build")]
    if len({dest for _, dest in builds}) != len(builds) or args.jobs < 1:
        raise ValueError("Use separate build directories and a positive --jobs count")
    for src, dest in builds:
        if dest in (*repos.values(), ROOT) or (dest / ".git").exists():
            raise ValueError(f"Refusing in-source build: {dest}")
        cache = dest / "CMakeCache.txt"
        if cache.exists() and Path(cache_values(cache)["CMAKE_HOME_DIRECTORY"]).resolve() != src:
            raise ValueError(f"Preserving foreign CMake cache at {cache}")
    for key, names in SUBMODULES.items():
        init_modules(repos[key], names)

    def build(src, dest, target, *options):
        run("cmake", "-S", src, "-B", dest, "-DCMAKE_BUILD_TYPE=Release", *options)
        run("cmake", "--build", dest, "--target", target, "--parallel", str(args.jobs))

    build(sim, headless, "rocos_mujoco_sim", "-DROCOS_MUJOCO_ENABLE_VISUALIZATION=OFF")
    override = os.getenv("ROCOS_DEPS_PREFIX")
    prefix = Path(override).expanduser().resolve() if override else app / "build/deps/prefix"
    if not override:
        # Pinocchio's example-robot-data submodule is unused by this build.
        init_modules(app / "3rdparty/pinocchio", ("cmake",))
        run("bash", "cmake/build_pinocchio.sh", "build", cwd=app)
    if not prefix.is_dir():
        raise ValueError(f"Missing dependency prefix: {prefix}")
    for dest, enabled in ((trace, "ON"), (normal, "OFF")):
        generator = [] if (dest / "CMakeCache.txt").exists() or not shutil.which("ninja") else ["-G", "Ninja"]
        build(app, dest, "rocosAppMain", *generator, f"-DROCOS_ENABLE_TRACE={enabled}",
              "-Upinocchio_DIR", f"-DCMAKE_PREFIX_PATH={prefix}")
    build(ROOT, ROOT / "build", "shm_recorder", f"-DROCOS_APP:PATH={app}")
    if not args.no_viz:
        viz = repos["viz"]
        if args.npm_ci or not (viz / "node_modules").exists():
            run("npm", "ci", cwd=viz)
    flags = ["--no-viz"] if args.no_viz else []
    run(sys.executable, "-m", "rocos_test", "doctor", "--normal", *flags)
    run(sys.executable, "-m", "rocos_test", "doctor", *flags)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--clone", action="store_true", help="Clone missing v3 checkouts only")
    parser.add_argument("--jobs", type=int, default=2)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--no-viz", action="store_true")
    group.add_argument("--npm-ci", action="store_true", help="Reinstall even if node_modules exists")
    try:
        prepare(parser.parse_args())
    except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
        print(f"Setup stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
