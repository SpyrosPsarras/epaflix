#!/usr/bin/env python3
import json
import subprocess
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("minio-setup.sh")
ACTIONS = {
    "s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket", "s3:GetBucketLocation",
    "s3:ListBucketMultipartUploads", "s3:ListMultipartUploadParts", "s3:AbortMultipartUpload",
}


class PolicyTest(unittest.TestCase):
    def test_policy_is_bucket_scoped(self):
        out = subprocess.run(["bash", str(SCRIPT), "--print-policy"], check=True, capture_output=True, text=True).stdout
        statements = json.loads(out)["Statement"]
        self.assertTrue(all(s["Effect"] == "Allow" for s in statements))
        resources = {r for s in statements for r in s["Resource"]}
        self.assertEqual(resources, {"arn:aws:s3:::volume-backups", "arn:aws:s3:::volume-backups/*"})
        self.assertEqual({a for s in statements for a in s["Action"]}, ACTIONS)

    def test_missing_item_names_exit_2(self):
        result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(result.returncode, 2)
        self.assertIn("MINIO_ADMIN_ITEM", result.stderr)


if __name__ == "__main__":
    unittest.main()
