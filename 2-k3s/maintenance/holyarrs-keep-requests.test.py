#!/usr/bin/env python3
import importlib.util
import unittest
import urllib.error
from pathlib import Path

spec = importlib.util.spec_from_file_location("keep", Path(__file__).parent / "files/holyarrs-keep-requests.py")
keep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(keep)


def ask(title, *people, kind="movie", state="available"):
    return {"title_id": title, "name": f"T{title}", "kind": kind, "state": state, "people": [{"id": p} for p in people]}


class FakeHolyArrs:
    """Serves two requests per page. kept: title id to its Keep mark; a title missing there answers 404."""

    def __init__(self, asks, kept, error=404):
        self.asks, self.kept, self.error, self.writes = asks, kept, error, []

    def __call__(self, path, body=None):
        if path == "users":
            return {"users": [{"id": 1}, {"id": 10}]}
        if path.startswith("asks?offset="):
            offset = int(path.split("=")[1])
            return {"asks": self.asks[offset:offset + 2], "total": len(self.asks)}
        title = int(path.split("/")[1])
        if title not in self.kept:
            raise urllib.error.HTTPError(path, self.error, "", {}, None)
        if body:
            self.writes.append(title)
            self.kept[title] = body["keep"]
        return {"keep": self.kept[title]}


class KeepRequestsTest(unittest.TestCase):
    def test_marks_only_the_persons_unkept_movies_and_shows_on_every_page(self):
        api = FakeHolyArrs([ask(1, 10), ask(2, 1), ask(3, 10, kind="show"), ask(4, 10), ask(5, 1, 10),
                            ask(6, 10, kind="artist"), ask(7, 10, state="turned_down"), ask(None, 10, state="approved")],
                           {1: False, 2: False, 3: False, 4: True, 5: False, 6: False, 7: False})
        keep.keep_requests(10, api)
        self.assertEqual(api.writes, [1, 3, 5])
        keep.keep_requests(10, api)
        self.assertEqual(api.writes, [1, 3, 5])

    def test_deleted_title_does_not_stop_the_rest(self):
        api = FakeHolyArrs([ask(1, 10), ask(2, 10)], {2: False})
        keep.keep_requests(10, api)
        self.assertEqual(api.writes, [2])

    def test_other_errors_fail(self):
        with self.assertRaises(urllib.error.HTTPError):
            keep.keep_requests(10, FakeHolyArrs([ask(1, 10)], {}, error=500))

    def test_unknown_person_fails(self):
        with self.assertRaises(SystemExit):
            keep.keep_requests(99, FakeHolyArrs([], {}))


if __name__ == "__main__":
    unittest.main()
