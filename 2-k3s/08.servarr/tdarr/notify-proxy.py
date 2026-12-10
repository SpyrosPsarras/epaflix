import json
import os
import re
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MEDIA = {"radarr": ("movie", "movie"), "sonarr": ("series", "show")}
STATES = {"queued": "queued", "waiting": "queued", "retrying": "queued", "running": "started",
          "done": "completed", "failed": "failed", "cancelled": "cancelled"}
HOLYARRS = ("holyarrs.servarr.svc.cluster.local", 6262)
JELLYFIN = ("jellyfin.servarr.svc.cluster.local", 8096)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.forward()

    def do_POST(self):
        if self.path == "/jellyfin":
            self.jellyfin()
        else:
            self.forward()

    def jellyfin(self):
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 4096:
                raise ValueError
            path = json.loads(self.rfile.read(size))["path"]
            library, _, rest = path.removeprefix("/media/").partition("/")
            if (not path.startswith("/media/") or library not in ("movies", "tvshows", "animes")
                    or not rest or ".." in rest.split("/")):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            self.send_error(400)
            return
        key = os.environ.get("JELLYFIN_API_KEY")
        if not key:
            self.send_error(503)
            return
        body = json.dumps({"Updates": [{"Path": f"/{library}/{rest}", "UpdateType": "Modified"}]}).encode()
        host, port = JELLYFIN
        connection = HTTPConnection(host, port, timeout=15)
        try:
            connection.request("POST", "/Library/Media/Updated", body,
                               {"Authorization": f'MediaBrowser Token="{key}"', "Content-Type": "application/json"})
            if not 200 <= connection.getresponse().status < 300:
                raise ValueError
        except (OSError, HTTPException, ValueError):
            print("Jellyfin notification request failed", flush=True)
            self.send_error(502)
            return
        finally:
            connection.close()
        self.send_response(204)
        self.end_headers()

    def forward(self):
        app, slash, path = self.path.removeprefix("/").partition("/")
        if not slash or app not in MEDIA or path.startswith("/"):
            self.send_error(404)
            return
        media, kind = MEDIA[app]
        target = urlsplit("/" + path)
        route = target.path
        command = re.fullmatch(r"/api/v3/command/([0-9]+)", route)
        if self.command == "GET":
            title = parse_qs(target.query).get("title", [""])[0]
            if route == f"/api/v3/{media}/lookup":
                self.reply([])
                return
            if route == "/api/v3/parse" and 0 < len(title) <= 1000:
                request = ("POST", "/api/v1/releases/name-check", {"name": title})
            elif command:
                request = ("GET", f"/api/v1/jobs/{command[1]}", None)
            else:
                self.send_error(404)
                return
        else:
            if route != "/api/v3/command":
                self.send_error(404)
                return
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 1024:
                    raise ValueError
                sent = json.loads(self.rfile.read(size))
                if app == "radarr":
                    [item] = sent["movieIds"]
                    expected = {"name": "RefreshMovie", "movieIds": [item]}
                else:
                    item = sent["seriesId"]
                    expected = {"name": "RefreshSeries", "seriesId": item}
                if sent != expected or type(item) is not int or item < 1:
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                self.send_error(400)
                return
            request = ("POST", f"/api/v1/titles/{item}/rescan", None)
        key = os.environ.get("HOLYARRS_API_KEY")
        if not key:
            self.send_error(503)
            return
        method, url, body = request
        host, port = HOLYARRS
        connection = HTTPConnection(host, port, timeout=15)
        try:
            connection.request(method, url, body and json.dumps(body).encode(),
                               {"X-Api-Key": key, "Content-Type": "application/json"})
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise ValueError
            record = json.loads(response.read(1024 * 1024))
            if url.endswith("/name-check"):
                found = record.get("title") or {}
                result = {media: self.item(found) if found.get("kind") == kind else {}}
            elif url.endswith("/rescan"):
                result = self.item({"id": record.get("job_id")})
            else:
                # HolyArrs 1.3.28 answers this route with Go field names, unlike its spec.
                result = {"status": STATES.get(record.get("state") or record.get("State"), "unknown")}
        except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError):
            print("HolyArrs notification request failed", flush=True)
            self.send_error(502)
            return
        finally:
            connection.close()
        self.reply(result)

    def reply(self, result):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())

    @staticmethod
    def item(record):
        item = record.get("id")
        return {"id": item} if type(item) is int else {}

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 18268), Handler).serve_forever()
