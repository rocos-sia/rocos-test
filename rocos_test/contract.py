"""Offline projection of sanitized Apifox exports. Never store raw exports in Git."""
import argparse
import json
import os
from pathlib import Path
from datetime import date

import yaml

from .environment import ROOT
from .provenance import digest

CONFIG = ROOT / "config"
SNAPSHOT = CONFIG / "openapi-snapshot.json"
INDEX = CONFIG / "http.json"
LABELS = {"OFFLINE_SNAPSHOT": "本地快照（未在线核对 Apifox）",
          "ONLINE_VERIFIED": "本地快照（已在线核对 Apifox）",
          "CONTRACT_DRIFT": "本地快照（Apifox 有差异，保留冻结判据）"}


def load(path):
    return json.loads(path.read_text())


def project(doc):
    schemas = doc["components"]["schemas"]

    def resolve(node):
        if "$ref" in node:
            return resolve(schemas[node["$ref"].split("/")[-1]])
        if "allOf" in node:
            merged = {"properties": {}, "required": []}
            for part in node["allOf"]:
                base = resolve(part)
                merged["properties"].update(base.get("properties", {}))
                merged["required"].extend(base.get("required", []))
            return merged
        return node

    def body(message):
        media, item = next(iter(message.get("content", {}).items()), ("", {}))
        return media, resolve(item.get("schema", {}))

    rows = []
    for path, methods in sorted(doc["paths"].items()):
        for verb, op in sorted(methods.items()):
            media, response = body(op["responses"]["200"])
            kind, request = body(op.get("requestBody", {}))
            data = resolve(response.get("properties", {}).get("data", {}))
            rows.append(dict(id=op["x-apifox-id"], name=op["summary"], method=verb.upper(), path=path,
                             lease=bool(op["security"]), media=media, body=kind or "none",
                             query=[p["name"] for p in op["parameters"] if p["in"] == "query" and p["required"]],
                             required=request.get("required", []), fields=data.get("required", [])))
    return {**doc["x-apifox"], "operations": rows}


def differences(local, online):
    # Include referenced components even when the operation list is unchanged.
    def objects(doc):
        return {**{f"{method.upper()} {path}": op for path, methods in doc["paths"].items()
                   for method, op in methods.items()},
                **{"schema " + key: val for key, val in doc["components"]["schemas"].items()},
                "securitySchemes": doc["components"]["securitySchemes"], "version": doc["info"]["version"]}
    left, right = objects(local), objects(online)
    return sorted(k for k in left.keys() | right.keys() if left.get(k) != right.get(k))


def source():
    doc = load(SNAPSHOT)
    api = yaml.safe_load((CONFIG / "baseline.yaml").read_text())["api"]
    if any(api[k] != doc["x-apifox"][k] for k in ("project", "branch", "module", "reviewed")) or (
            api["version"] != doc["info"]["version"] or project(doc) != load(INDEX)):
        raise ValueError("Apifox snapshot, baseline and generated HTTP index disagree")
    result = dict(**doc["x-apifox"], version=api["version"], sha256=digest(SNAPSHOT),
                  status="OFFLINE_SNAPSHOT")
    path = os.getenv("ROCOS_APIFOX_SNAPSHOT")
    if path:
        export = Path(path).expanduser().resolve()
        if export.samefile(SNAPSHOT):
            raise ValueError("Supply a separate fresh Apifox export")
        online = load(export)
        meta = online["x-apifox"]
        if any(meta[k] != api[k] for k in ("project", "branch", "module")):
            raise ValueError("Wrong Apifox project, branch or module")
        if date.fromisoformat(meta["reviewed"]) != date.today():
            raise ValueError("Use today's Apifox export or unset ROCOS_APIFOX_SNAPSHOT for offline checks")
        changes = differences(doc, online)
        result.update(status="CONTRACT_DRIFT" if changes else "ONLINE_VERIFIED",
                      compared_sha256=digest(export), compared_date=meta["reviewed"], differences=changes)
    result["label"] = LABELS[result["status"]]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--generate", action="store_true", help="Regenerate the HTTP index during maintenance")
    args = parser.parse_args()
    if args.generate:
        INDEX.write_text(json.dumps(project(load(SNAPSHOT)), ensure_ascii=False, indent=2) + "\n")
    info = source()
    print(json.dumps(info, ensure_ascii=False, indent=2))
    raise SystemExit(int(info["status"] == "CONTRACT_DRIFT"))
