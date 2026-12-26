"""Send an existing Gmail draft over the Gmail REST API, for instances/google/workspace.py.

Access tokens are refreshed in memory; nothing is written to disk.
"""

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"


class Auth:
    """Refresh-token grant. One access token shared by all sessions in the pod."""

    def __init__(self, client_id, client_secret, refresh_token):
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self._token, self._expires, self._lock = None, 0.0, threading.Lock()

    def token(self):
        with self._lock:
            if self._token and time.time() < self._expires - 60:
                return self._token
            data = urllib.parse.urlencode({
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            }).encode()
            try:
                with urllib.request.urlopen(urllib.request.Request(TOKEN_URL, data=data), timeout=30) as resp:
                    body = json.load(resp)
            except urllib.error.HTTPError as e:
                raise RuntimeError(f"Gmail token refresh failed ({e.code}): {e.read().decode(errors='replace')[:300]}. "
                                   "Re-run tools/bootstrap-gmail.py if the refresh token was revoked.") from None
            self._token = body["access_token"]
            self._expires = time.time() + body.get("expires_in", 3600)
            return self._token


AUTH = None


def _api(method, path, params=None, body=None):
    url = API + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
    req = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {AUTH.token()}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"Gmail API {method} {path} -> HTTP {e.code}: {detail}") from None


def _send_draft(draft_id):
    m = _api("POST", "/drafts/send", body={"id": draft_id})
    return {"sent": True, "message_id": m["id"], "thread_id": m.get("threadId")}
