#!/usr/bin/env python3
import unittest
from pathlib import Path

import yaml

PLANS = Path(__file__).resolve().parent / "system-upgrade-plans.yaml"


class PlanTests(unittest.TestCase):
    def test_plans_cordon_without_drain(self):
        # Why: see the comment above `cordon` in the plans.
        plans = [doc for doc in yaml.safe_load_all(PLANS.read_text()) if doc]
        self.assertEqual({p["metadata"]["name"] for p in plans}, {"k3s-server", "k3s-agent"})
        for plan in plans:
            with self.subTest(plan=plan["metadata"]["name"]):
                self.assertNotIn("drain", plan["spec"])
                self.assertIs(plan["spec"]["cordon"], True)


if __name__ == "__main__":
    unittest.main()
