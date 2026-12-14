#!/usr/bin/env python3
"""Bundle packaged subchart schemas into a chart's values.schema.json, so Helm needs no external $ref.

Helm 4.3.3 refuses every http(s) and file $ref in values.schema.json (GHSA-93vf-7wpc-3qjq). The immich chart
points $defs.common at the bjw-s common schema URL, but its package already holds that schema, self-contained,
as charts/common/values.schema.json with the same $id. Embedding it under $defs lets JSON Schema resolve the
$ref inside the document. Fails if an external $ref has no packaged schema, or that schema has its own.

Usage: bundle_schema.py <unpacked chart dir>
"""
import json
import pathlib
import sys


def refs(node):
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("$ref", "$dynamicRef") and isinstance(value, str):
                yield value
            yield from refs(value)
    elif isinstance(node, list):
        for value in node:
            yield from refs(value)


def external(node):
    return sorted({r.split("#")[0] for r in refs(node) if not r.startswith("#")})


def main(chart):
    chart = pathlib.Path(chart)
    path = chart / "values.schema.json"
    schema = json.loads(path.read_text())
    packaged = {}
    for sub in sorted((chart / "charts").glob("*/values.schema.json")):
        doc = json.loads(sub.read_text())
        if doc.get("$id"):
            packaged[doc["$id"]] = (sub.parent.name, doc)
    defs = schema.setdefault("$defs", {})
    embedded = {d.get("$id") for d in defs.values() if isinstance(d, dict)}
    for url in external(schema):
        if url in embedded:
            continue
        if url not in packaged:
            sys.exit(f"{path}: external $ref {url} has no packaged subchart schema with that $id")
        name, doc = packaged[url]
        if external(doc):
            sys.exit(f"{chart}/charts/{name}/values.schema.json has external $refs itself: {external(doc)[:3]}")
        defs[f"{name}_bundled"] = doc
        embedded.add(url)
    path.write_text(json.dumps(schema, indent=2) + "\n")


if __name__ == "__main__":
    main(sys.argv[1])
