"""Binary formats v1. All time windows use host CLOCK_MONOTONIC nanoseconds."""
import json
import math
import struct
from pathlib import Path

from .lifecycle import validate

CONTROL = struct.Struct("<12QIIiI16s")
JOINT = struct.Struct("<12d")
SHM = struct.Struct("<7Qd4I")
FIELDS = ("reference", "command", "position_target", "velocity_target", "torque_target",
          "position", "velocity", "torque", "load", "following_error", "status_word", "mode")


def save(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    tmp.replace(path)


def lines(path, *, partial=False):
    if path.exists():
        with path.open() as stream:
            for line in stream:
                if line.endswith("\n"):
                    yield json.loads(line)
                elif not partial:
                    raise ValueError(f"Truncated record: {path}")


def frames(path, *, partial=False):
    """Yield timestamp, unpacked header and original record, including PDO bytes."""
    with path.open("rb") as source:
        magic = source.read(8)
        if magic not in (b"ROCTRL01", b"ROSHM001"):
            raise ValueError(f"Unknown trace format: {path}")
        control = magic == b"ROCTRL01"
        if control != (path.name != "shm.bin"):
            raise ValueError(f"Unexpected trace type: {path}")
        spec = CONTROL if control else SHM
        if not control:
            meta = json.loads(path.with_name("shm.json").read_text())
            payload = meta["input_bytes"] + meta["output_bytes"]
            if meta["abi"] != 2 or not 0 <= payload <= 2**24:
                raise ValueError("Invalid SHM layout")
        while header := source.read(spec.size):
            if len(header) != spec.size:
                if partial:
                    return
                raise ValueError(f"Incomplete header: {path}")
            fields = spec.unpack(header)
            if control:
                if fields[13] > 50:
                    raise ValueError("Invalid joint count")
                payload = fields[13] * JOINT.size
            body = source.read(payload)
            if len(body) != payload:
                if partial:
                    return
                raise ValueError(f"Incomplete sample: {path}")
            yield fields[0], fields, header + body


def joints(raw):
    for values in JOINT.iter_unpack(raw[CONTROL.size:]):
        yield dict(zip(FIELDS, values))


def read_pdo(raw, layout):
    """Preserve signedness-neutral PDO bytes. Little-endian decode depends on drive type."""
    for item in layout["pdo"]:
        start = SHM.size + item["offset"]
        if item["direction"] == "out":
            start += layout["input_bytes"]
        yield item, raw[start:start + item["size"]]


def triggers(data, overrun_us, run_id=None):
    for row in lines(data / "events.jsonl", partial=True):
        if run_id is not None and row.get("run_id") != run_id:
            continue
        if row["accepted"] and row["to"] == "ERROR_STATE":
            yield row["mono_ns"], "error_state"
    for row in lines(data / "commands.jsonl", partial=True):
        if run_id is not None and row.get("run_id") != run_id:
            continue
        if row["kind"] == "response" and row.get("success") is False:
            yield row["mono_ns"], "command_failure"
        if row["kind"] == "heartbeat_timeout":
            yield row["mono_ns"], "app_heartbeat_timeout"
        if row["kind"] == "lua_finished" and row["code"]:
            yield row["mono_ns"], "lua_failure"
    for row in lines(data / "bus.jsonl", partial=True):
        if row["kind"] == "heartbeat_timeout":
            yield row["mono_ns"], "heartbeat_timeout"
    control = data / "control.bin"
    if control.exists():
        previous = set()
        for stamp, header, raw in frames(control, partial=True):
            active = set()
            if header[14] < 0:
                active.add("cycle_error")
            if max(header[7], header[11]) > overrun_us * 1000:
                active.add("cycle_overrun")
            if any(math.isfinite(j["status_word"]) and int(j["status_word"]) & 8
                   for j in joints(raw)):
                active.add("drive_fault")
            for reason in sorted(active - previous):
                yield stamp, reason
            previous = active


def archive(run, settings, faults=None):
    """Cut merged windows from already spooled data, even after an abnormal exit."""
    data = run / "data"
    windows = []
    if faults is None:
        faults = triggers(data, settings["overrun_us"])
    for stamp, reason in sorted(faults):
        start = stamp - int(settings["before_s"] * 1e9)
        end = stamp + int(settings["after_s"] * 1e9)
        if windows and start <= windows[-1]["end_ns"]:
            windows[-1]["end_ns"] = end
        else:
            windows.append(dict(start_ns=start, end_ns=end, triggers=[], coverage={}))
        windows[-1]["triggers"].append(dict(mono_ns=stamp, reason=reason))

    for window in windows:
        folder = run / "faults" / str(window["triggers"][0]["mono_ns"])
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("control.bin", "shm.bin"):
            source = data / name
            if not source.exists():
                continue
            if name == "shm.bin":
                (folder / "shm.json").write_bytes((data / "shm.json").read_bytes())
            first = last = None
            count = 0
            with (folder / name).open("wb") as out:
                out.write(b"ROCTRL01" if name == "control.bin" else b"ROSHM001")
                for stamp, _, raw in frames(source, partial=True):
                    if stamp > window["end_ns"]:
                        break
                    if stamp >= window["start_ns"]:
                        out.write(raw)
                        first = first or stamp
                        last = stamp
                        count += 1
            window["coverage"][name] = dict(first_ns=first, last_ns=last, samples=count,
                                            pre_short=first is None or first > window["start_ns"] + 2000000,
                                            post_short=last is None or last < window["end_ns"] - 2000000)
        for name in ("commands.jsonl", "events.jsonl", "bus.jsonl"):
            with (folder / name).open("w") as stream:
                for row in lines(data / name, partial=True):
                    if window["start_ns"] <= row["mono_ns"] <= window["end_ns"]:
                        stream.write(json.dumps(row) + "\n")
        save(folder / "window.json", window)
    return len(windows)


def analyze(run, result=None):
    run = Path(run)
    data = run / "data"
    manifest = json.loads((run / "manifest.json").read_text())
    if result is None:
        result = {}
    result.update(samples={}, events=0, requests=0, motions_finished=0, errors=[], failures=[])
    from .incidents import scheduled
    expected = scheduled(run, manifest, lines)
    result["expected_incident"] = expected
    faults = []
    seen = set()
    run_id = manifest["run_id"] if manifest.get("format", 1) >= 2 else None
    for stamp, reason in triggers(data, manifest["blackbox"]["overrun_us"], run_id):
        faults.append((stamp, reason))
        if expected.get(reason) == stamp:
            continue
        if reason not in seen and reason in {"cycle_error", "cycle_overrun", "drive_fault", "error_state", "lua_failure"}:
            seen.add(reason)
            message = f"Unexpected fault: {reason}"
            result["errors"].append(message)
            result["failures"].append(message)
    result["fault_windows"] = archive(run, manifest["blackbox"], faults)
    links = set()
    for stream in ("shm", "control"):
        if stream == "control" and not manifest["trace"]:
            continue
        count = duplicate = crossed = stale = 0
        first = 0
        worst_interval = 0
        previous = 0
        for stamp, h, _ in frames(data / (stream + ".bin")):
            if stamp < previous:
                result["errors"].append(f"{stream} time went backwards")
                break
            first = first or stamp
            interval = h[7] if stream == "control" else stamp - (previous or stamp)
            worst_interval = max(interval, worst_interval)
            previous = stamp
            flags = h[15] if stream == "control" else h[-1]
            if stream == "control":
                if flags & 8 and "Ambiguous controller state" not in result["errors"]:
                    result["errors"].append("Ambiguous controller state")
                if h[3] or h[4]:
                    links.add((h[3], h[4]))
            count += 1
            crossed += bool(flags & 1)
            duplicate += bool(flags & 2)
            if stream=="shm" and flags & 4 and "begin" in expected and not expected["begin"]<=stamp<=expected["end"]:
                if "Stale SHM outside injection" not in result["errors"]:
                    result["errors"].append("Stale SHM outside injection")
            stale += bool(flags & 4)
        result["samples"][stream] = dict(count=count, repeated=duplicate, crossed=crossed, stale=stale,
                                          first_ns=first, last_ns=previous, max_interval_ns=worst_interval)
    validate(run, manifest, result, lines)
    known = {(m["motion_id"], m["request_id"]) for m in result.get("motions", [])}
    for link in sorted(links - known):
        result["errors"].append(f"Unknown control motion/request pair {link}")
    bus = result["samples"]["shm"]
    if bus["count"] - bus["repeated"] < 2:
        result["errors"].append("No advancing SHM timestamps")
    save(run / "analysis.json", result)
    return result
