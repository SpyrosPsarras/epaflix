#!/usr/bin/env python3
"""ci.yml skips a job on a PR only when needed-jobs.py says so, and that list covers every path the job names."""
import importlib.util
import json
import os
import re
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("needed_jobs", ROOT / ".github/scripts/needed-jobs.py")
plan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(plan)
CI = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]


def needed(*changed):
    return {job for job, run in plan.needed(changed).items() if run}


def validate(**results):
    """Exit code of the validate job; results maps a job to its result, `plan` to its outputs."""
    needs = {job: {"result": "success", "outputs": {}} for job in CI["validate"]["needs"]}
    needs["plan"]["outputs"] = results.pop("plan", dict.fromkeys(plan.JOBS, "true"))
    for job, result in results.items():
        needs[job.replace("_", "-")]["result"] = result
    return subprocess.run(["bash", "-c", CI["validate"]["steps"][0]["run"]], capture_output=True,
                          env={**os.environ, "NEEDS": json.dumps(needs)}).returncode


class NeededJobsTest(unittest.TestCase):
    def test_each_optional_job_is_wired(self):
        self.assertEqual(set(plan.JOBS), set(CI["plan"]["outputs"]))
        for job in plan.JOBS:
            self.assertEqual(CI["plan"]["outputs"][job], f"${{{{ steps.plan.outputs.{job} }}}}")
            self.assertEqual(CI[job]["needs"], "plan")
            self.assertEqual(CI[job]["if"], f"needs.plan.outputs.{job} == 'true'")
        self.assertEqual({job for job in CI if CI[job].get("needs") == "plan"}, set(plan.JOBS))
        self.assertEqual(set(CI["validate"]["needs"]), set(CI) - {"validate", "deploy"})

    def test_each_path_an_optional_job_names_makes_it_run(self):
        for job in plan.JOBS:
            text = "\n".join(step.get("run", "") for step in CI[job]["steps"])
            paths = set(re.findall(r"(?:2-k3s|inputs|images|\.github)/[\w./-]*\w", text))
            self.assertTrue(paths, job)
            for path in paths:
                self.assertIn(job, needed(path, path + "/"), path)

    def test_an_app_bump_skips_every_optional_job(self):
        self.assertEqual(needed("2-k3s/18.cloudflare-tunnel/deployment.yaml", "2-k3s/08.servarr/kustomization.yaml"), set())

    def test_one_matching_file_is_enough(self):
        self.assertEqual(needed("README.md", "2-k3s/01.kube-vip/daemonset.yaml"), {"kube-vip"})

    def test_a_ci_change_runs_everything(self):
        for path in (".github/workflows/ci.yml", ".github/scripts/run-parallel.py", ".github/hooks/requirements.txt"):
            self.assertEqual(needed(path), set(plan.JOBS))

    def test_validate_accepts_only_planned_skips(self):
        skip = {**dict.fromkeys(plan.JOBS, "true"), "alerts": "false"}
        self.assertEqual(validate(), 0)
        self.assertEqual(validate(plan=skip, alerts="skipped"), 0)
        self.assertNotEqual(validate(alerts="skipped"), 0, "skipped although needed")
        self.assertNotEqual(validate(plan=skip, alerts="failure"), 0)
        self.assertNotEqual(validate(plan=skip, alerts="skipped", kube_vip="cancelled"), 0)
        self.assertNotEqual(validate(plan={}, alerts="skipped"), 0, "no plan")
        self.assertNotEqual(validate(plan=skip, checks="skipped"), 0, "checks is never optional")


if __name__ == "__main__":
    unittest.main()
