"""Fingerprint what actually ran, including an uncommitted working tree."""
import hashlib
import os
from pathlib import Path
import subprocess


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def git_info(path):
    def git(*args):
        return subprocess.check_output(["git", "-C", path, *args])
    commit = git("rev-parse", "HEAD").decode().strip()
    changes = git("diff", "--binary", "--no-ext-diff", "HEAD", "--")
    untracked = git("ls-files", "-z", "--others", "--exclude-standard").split(b"\0")
    sha = hashlib.sha256(changes)
    for name in sorted(filter(None, untracked)):
        file = path / os.fsdecode(name)
        sha.update(name + b"\0")
        if file.is_symlink():
            sha.update(os.readlink(os.fsencode(file)))
        elif file.is_file():
            sha.update(digest(file).encode())
    return {"changes": git("status", "--porcelain").decode(errors="replace").splitlines(),
            "commit": commit, "branch": git("branch", "--show-current").decode().strip(),
            "dirty": bool(git("status", "--porcelain")), "changes_sha256": sha.hexdigest()}


def fingerprint(path):
    return {"path": str(path.resolve()), "bytes": path.stat().st_size, "sha256": digest(path)}


def loaded_libraries(pid):
    libraries = {}
    for row in Path(f"/proc/{pid}/maps").read_text().splitlines():
        fields = row.split(maxsplit=5)
        if len(fields) != 6 or not fields[5].startswith("/"):
            continue
        path = Path(fields[5])
        if not path.name.startswith(("librobot.so", "liblogger.so", "libmujoco.so")):
            continue
        if path.stat().st_ino != int(fields[4]):
            raise RuntimeError(f"Library replaced during startup: {path}")
        if path.name not in libraries:
            libraries[path.name] = fingerprint(path)
    return libraries
