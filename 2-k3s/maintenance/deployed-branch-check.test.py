#!/usr/bin/env python3
import importlib.util
import unittest
from datetime import datetime, timezone
from pathlib import Path

spec = importlib.util.spec_from_file_location("check", Path(__file__).parent / "files/deployed-branch-check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
NOW = datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)


def commit(sha, time, parents):
    return {"sha": sha * 9, "parents": [{}] * parents, "commit": {"committer": {"date": f"2026-12-23T{time}:00Z"}}}


def stuck(status, *commits):
    return check.stuck({"status": status, "commits": list(commits)}, NOW)


class StuckTest(unittest.TestCase):
    def test_up_to_date(self):
        self.assertIsNone(stuck("identical"))

    def test_fresh_merge_of_old_commits_is_fine(self):
        self.assertIsNone(stuck("ahead", commit("a", "09:00", 1), commit("b", "14:45", 2)))

    def test_old_merge_is_stuck_even_after_a_fresh_one(self):
        self.assertIn("bbbbbbbbb", stuck("ahead", commit("b", "14:20", 2), commit("c", "14:58", 2)))

    def test_diverged_is_stuck(self):
        self.assertIn("diverged", stuck("diverged"))


if __name__ == "__main__":
    unittest.main()
