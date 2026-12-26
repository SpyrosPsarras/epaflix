#!/usr/bin/env python3
"""Mark every movie and show one HolyArrs person requested as Keep, so no clean-up rule removes it.

Music needs no mark: HolyArrs has no clean-up rules for it. Exits non-zero when
HolyArrs fails or the person is gone, so the Job fails instead of protecting nothing.
"""
import json
import os
import urllib.error
import urllib.request

URL = os.environ.get("HOLYARRS_URL", "http://holyarrs:6262")


def call(path, body=None):
    req = urllib.request.Request(
        URL + "/api/v1/" + path, method="PUT" if body else "GET",
        data=json.dumps(body).encode() if body else None,
        headers={"X-Api-Key": os.environ["HOLYARRS_API_KEY"], "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def requested(user, call):
    """Title id to name of the movies and shows the person requested, alone or with others."""
    asks = []
    while True:
        page = call(f"asks?offset={len(asks)}")
        asks += page["asks"]
        if not page["asks"] or len(asks) >= page["total"]:
            break
    return {a["title_id"]: a["name"] for a in asks
            if a["kind"] in ("movie", "show") and a.get("title_id") and a["state"] != "turned_down"
            and any(p["id"] == user for p in a["people"])}


def keep_requests(user, call):
    if not any(u["id"] == user for u in call("users")["users"]):
        raise SystemExit(f"FAIL: HolyArrs has no user {user}")
    titles = requested(user, call)
    marked = 0
    for title, name in sorted(titles.items()):
        try:
            if call(f"titles/{title}/keep")["keep"]:
                continue
            call(f"titles/{title}/keep", {"keep": True})
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            continue  # deleted by hand; the request stays in the list
        marked += 1
        print(f"keep: {name} ({title})")
    print(f"user {user}: {len(titles)} requested titles, {marked} newly kept")


if __name__ == "__main__":
    keep_requests(int(os.environ["KEEP_USER_ID"]), call)
