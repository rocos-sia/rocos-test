"""Convert Apifox listEndpoints/listDataSchemas results to a sanitized OpenAPI subset."""
import argparse
from datetime import date
import json
from pathlib import Path


def schema(value, properties=False):
    if isinstance(value, list):
        return [schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if not properties and (key.startswith("x-") or key in {
                "examples", "example", "default", "mock", "description", "title", "externalDocs", "$id"}):
            continue
        if key == "$ref" and not properties:
            if not item.startswith("#/definitions/"):
                raise ValueError("External schema reference")
            result[key] = item.replace("#/definitions/", "#/components/schemas/")
        else:
            result[key] = schema(item, key == "properties")
    return result


def snapshot(endpoints, models, metadata, version):
    paths, schemas = {}, {}
    for item in [*endpoints, *models]:
        if item["projectId"] != metadata["project"] or item["moduleId"] != metadata["module"]:
            raise ValueError("Unexpected project or module in export")
    for item in models:
        schemas[str(item["id"])] = schema(item["jsonSchema"])
    for item in endpoints:
        methods = paths.setdefault(item["path"], {})
        method = item["method"].lower()
        if method in methods:
            raise ValueError("Duplicate operation in export")
        params = [{"in": loc, "name": p["name"], "required": bool(p.get("required")),
                   "schema": schema(p.get("schema") or {})}
                  for loc, group in item["parameters"].items() for p in group if p.get("enable") is not False]
        auth = [{"clientId": [], "controlToken": []}] if item.get("auth", {}).get("type") else []
        op = {"x-apifox-id": item["id"], "summary": item["name"], "security": auth,
              "parameters": params, "responses": {}}
        body = item["requestBody"]
        if body["type"] != "none":
            op["requestBody"] = {"required": bool(body.get("required")), "content": {
                body["type"]: {"schema": schema(body.get("jsonSchema") or {})}}}
        for row in item["responses"]:
            code = str(row["code"])
            if code in op["responses"]:
                raise ValueError("Multiple responses for the same HTTP status")
            response = {"description": row.get("name") or code}
            if row.get("mediaType"):
                response["content"] = {row["mediaType"]: {"schema": schema(row.get("jsonSchema") or {})}}
            op["responses"][code] = response
        methods[method] = op
    return {"openapi": "3.1.0", "info": {"title": "ROCOS API", "version": version},
            "x-apifox": metadata, "paths": paths, "components": {"securitySchemes": {
                "clientId": {"type": "apiKey", "in": "header", "name": "X-Rocos-Client-Id"},
                "controlToken": {"type": "apiKey", "in": "header", "name": "X-Rocos-Control-Token"}},
                "schemas": schemas}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("endpoints", type=Path)
    parser.add_argument("schemas", type=Path)
    parser.add_argument("--branch", type=int, required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    meta = dict(project=8387612, module=7912103, branch=args.branch, reviewed=date.today().isoformat())
    doc = snapshot(json.loads(args.endpoints.read_text())["items"],
                   json.loads(args.schemas.read_text())["items"], meta, args.version)
    print(json.dumps(doc, sort_keys=True, ensure_ascii=False, indent=2))
