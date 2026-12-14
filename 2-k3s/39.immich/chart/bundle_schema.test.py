#!/usr/bin/env python3
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parent / "bundle_schema.py"
URL = "https://example.invalid/common/values.schema.json"


def chart(root, parent_ref=URL, common=None):
    root = pathlib.Path(root)
    (root / "charts/common").mkdir(parents=True)
    (root / "values.schema.json").write_text(json.dumps({
        "type": "object",
        "$defs": {"common": {"$ref": parent_ref}},
        "properties": {"controllers": {"$ref": "#/$defs/common/properties/controllers"}}}))
    common = common or {"$id": URL, "type": "object",
                        "properties": {"controllers": {"type": "object", "$ref": "#/$defs/ctl"}},
                        "$defs": {"ctl": {"type": "object"}}}
    (root / "charts/common/values.schema.json").write_text(json.dumps(common))
    return root


def run(root):
    return subprocess.run([sys.executable, str(SCRIPT), str(root)], capture_output=True, text=True)


class Bundle(unittest.TestCase):
    def test_embeds_the_packaged_schema_under_its_id(self):
        with tempfile.TemporaryDirectory() as d:
            root = chart(d)
            self.assertEqual(run(root).returncode, 0)
            s = json.loads((root / "values.schema.json").read_text())
            common = json.loads((root / "charts/common/values.schema.json").read_text())
            self.assertEqual(s["$defs"]["common"], {"$ref": URL})
            self.assertEqual(s["$defs"]["common_bundled"], common)

    def test_second_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = chart(d)
            run(root)
            first = (root / "values.schema.json").read_text()
            self.assertEqual(run(root).returncode, 0)
            self.assertEqual((root / "values.schema.json").read_text(), first)

    def test_ref_without_a_packaged_schema_fails(self):
        with tempfile.TemporaryDirectory() as d:
            r = run(chart(d, parent_ref="https://example.invalid/other.json"))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("no packaged subchart schema", r.stderr)

    def test_packaged_schema_with_its_own_external_ref_fails(self):
        with tempfile.TemporaryDirectory() as d:
            r = run(chart(d, common={"$id": URL, "$ref": "https://example.invalid/more.json"}))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("external $refs itself", r.stderr)


if __name__ == "__main__":
    unittest.main()
