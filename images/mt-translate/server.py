"""mt-translate: HolyArrs' openai subtitle translator, answered by local MT models.

HolyArrs sends an OpenAI chat request: a system prompt naming the languages
("... from English to Greek. The user message is JSON ...") and a user message
{"lines":[{"n":1,"text":"..."}]}. This server translates each line with a
CTranslate2 Marian model and answers {"lines":[...]} with exactly the same
numbers in the same order. One request runs at a time; there is no key, the
NetworkPolicy admits only HolyArrs.

`python server.py` serves on :8000. `python server.py --selftest` loads the real
models and translates a few lines (run at image build time).
"""
import json
import os
import re
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from seg import is_sign, merge_cue, plain, split_cue

MODEL_ID = "mt"
LANGS = {"Greek": "el", "Russian": "ru"}
MAX_BODY = 1 << 20
MAX_LINES = 200  # HolyArrs' largest chunk (translate.MaxChunk)
MAX_TEXT = 2000
_PAIR = re.compile(r" from (.+?) to (.+?)\. The user message is JSON")


class BadRequest(Exception):
    pass


class Engine:
    """The two CTranslate2 models and their tokenizers, one call at a time."""

    def __init__(self, root, threads):
        import ctranslate2
        from transformers import AutoTokenizer

        self.models = {}
        for lang in LANGS.values():
            d = f"{root}/{lang}"
            self.models[lang] = (
                ctranslate2.Translator(d, device="cpu", compute_type="int8", inter_threads=1, intra_threads=threads),
                AutoTokenizer.from_pretrained(f"{d}/tok"),
            )
        self.lock = threading.Lock()

    def __call__(self, lang, segments):
        tr, tok = self.models[lang]
        src = [tok.convert_ids_to_tokens(tok.encode(s)) for s in segments]
        with self.lock:
            res = tr.translate_batch(src, beam_size=2, max_batch_size=40, max_decoding_length=256, repetition_penalty=1.1)
        return [tok.decode(tok.convert_tokens_to_ids(r.hypotheses[0]), skip_special_tokens=True).strip() for r in res]


def parse(body):
    """Return (target language, lines) from a HolyArrs chat request, or raise BadRequest."""
    try:
        req = json.loads(body)
    except ValueError:
        raise BadRequest("the body is not JSON")
    msgs = req.get("messages") if isinstance(req, dict) else None
    if not isinstance(msgs, list) or not all(
            isinstance(m, dict) and isinstance(m.get("role"), str) and isinstance(m.get("content"), str) for m in msgs):
        raise BadRequest("messages must be a list of objects with string role and content")
    system = " ".join(m["content"] for m in msgs if m["role"] == "system")
    users = [m["content"] for m in msgs if m["role"] == "user"]
    if not users:
        raise BadRequest("there is no user message")
    try:
        data = json.loads(users[-1])
    except ValueError:
        raise BadRequest("the user message is not JSON")
    lines = data.get("lines") if isinstance(data, dict) else None
    pairs = _PAIR.findall(system)
    if not pairs or pairs[-1][0] != "English" or pairs[-1][1] not in LANGS:
        raise BadRequest("only English to Greek or Russian is translated here")
    if not isinstance(lines, list) or not 0 < len(lines) <= MAX_LINES:
        raise BadRequest(f"lines must hold 1 to {MAX_LINES} items")
    for item in lines:
        if not (isinstance(item, dict) and type(item.get("n")) is int and isinstance(item.get("text"), str)
                and len(item["text"]) <= MAX_TEXT):
            raise BadRequest("each line needs an integer n and a text of at most %d characters" % MAX_TEXT)
    return LANGS[pairs[-1][1]], lines


def translate_lines(lang, lines, engine):
    """One output line per input line, same numbers and order."""
    plans, segs = [], []
    for item in lines:
        text = item["text"]
        if not plain(text) or is_sign(text):
            plans.append(None)  # kept as it is
            continue
        s, p = split_cue(text)
        plans.append((p, len(segs), len(s)))
        segs.extend(s)
    uniq = list(dict.fromkeys(segs))  # the same text once per request
    # the models answer nothing for karaoke syllables ("u", "r"); HolyArrs treats an empty
    # line as missing and fails the file after 8 empty calls, so an empty sentence keeps its source
    done = {s: (t if plain(t) else s) for s, t in zip(uniq, engine(lang, uniq))} if uniq else {}
    out, kept = [], plans.count(None)
    for item, plan in zip(lines, plans):
        text = item["text"] if plan is None else merge_cue(plan[0], [done[s] for s in segs[plan[1]:plan[1] + plan[2]]])
        if plan is not None and not plain(text):  # still empty after rebuilding: keep the line
            text, kept = item["text"], kept + 1
        out.append({"n": item["n"], "text": text})
    return out, {"segments": len(uniq), "kept": kept}


def make_handler(engine):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # one JSON line per translate request instead
            pass

        def do_GET(self):
            if self.path == "/healthz":
                self._send(200, {"ok": True})
            elif self.path == "/v1/models":
                self._send(200, {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "local"}]})
            else:
                self._send(404, {"error": {"message": "not found", "type": "invalid_request_error"}})

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.close_connection = True  # the body stays unread
                return self._send(404, {"error": {"message": "not found", "type": "invalid_request_error"}})
            t0 = time.monotonic()
            log = {"event": "translate"}
            try:
                try:
                    size = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    size = -1
                if not 0 < size <= MAX_BODY:
                    self.close_connection = True  # the body stays unread
                    raise BadRequest("Content-Length must be 1 byte to 1 MiB")
                lang, lines = parse(self.rfile.read(size))
                log.update(lang=lang, lines=len(lines))
                out, stats = translate_lines(lang, lines, engine)
                log.update(stats)
                content = json.dumps({"lines": out}, ensure_ascii=False)
                self._send(200, {
                    "id": "mt-" + uuid.uuid4().hex, "object": "chat.completion", "created": int(time.time()), "model": MODEL_ID,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                })
                log["status"] = 200
            except BadRequest as e:
                log.update(status=400, error=str(e))
                self._send(400, {"error": {"message": str(e), "type": "invalid_request_error"}})
            except Exception as e:  # the model failed: HolyArrs retries a 5xx
                log.update(status=500, error=e.__class__.__name__)
                self._send(500, {"error": {"message": "translation failed", "type": "server_error"}})
            log["ms"] = round((time.monotonic() - t0) * 1000)
            print(json.dumps(log), flush=True)

    return Handler


def selftest(engine):
    lines = [{"n": 1, "text": "Where are you going?"}, {"n": 2, "text": "- I don't know.\n- Me neither."},
             {"n": 3, "text": "FOOL NIGHT"}]
    for lang, script in (("el", r"[\u0370-\u03ff]"), ("ru", r"[\u0400-\u04ff]")):
        out, _ = translate_lines(lang, lines, engine)
        print(lang, json.dumps(out, ensure_ascii=False))
        assert [o["n"] for o in out] == [1, 2, 3]
        assert re.search(script, out[0]["text"]) and re.search(script, out[1]["text"])
        assert out[1]["text"].count("\n- ") == 1 and out[1]["text"].startswith("- ")
        assert out[2]["text"] == "FOOL NIGHT"
    print("selftest ok")


def main():
    engine = Engine(os.environ.get("MT_MODELS", "/models"), int(os.environ.get("MT_THREADS", "4")))
    if sys.argv[1:] == ["--selftest"]:
        return selftest(engine)
    port = int(os.environ.get("MT_PORT", "8000"))
    print(json.dumps({"event": "start", "port": port}), flush=True)
    ThreadingHTTPServer(("", port), make_handler(engine)).serve_forever()


if __name__ == "__main__":
    main()
