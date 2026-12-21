# mt-translate

HolyArrs' subtitle translator for English to Greek and Russian, run on CPU with translation-only (MT) models instead of a chat LLM. HolyArrs talks to it with its built-in `openai` translator, so nothing in HolyArrs changes but the translator address.

Chosen by the owner on 2026-12-19 after a side-by-side test of 10 models on Normal People S01E09, Fool Night S01E06 and Death Parade S01E02 (chrF, COMET and a human read of the Greek):

| Language | Model (pinned commit in `build_models.py`) | Licence | chrF | Speed, 4 threads |
|---|---|---|---|---|
| Greek | `Helsinki-NLP/opus-mt-tc-big-en-el` | CC-BY-4.0 | 41.8 | ~1,070 cues/min |
| Russian | `Helsinki-NLP/opus-mt-en-ru` | Apache-2.0 | 38.9 | ~2,500 cues/min |

The Greek reads stiff and formal, with the occasional wrong word, but it does not invent lines. NLLB scored about the same but added replies such as "- Τι;" that were not in the English.

## API

- `POST /v1/chat/completions`: HolyArrs' request. The languages come from its system prompt (`... from English to Greek. The user message is JSON ...`), and only English to Greek or Russian is accepted; anything else gets a 400. The user message `{"lines":[{"n":1,"text":"..."}]}` is answered with `{"lines":[...]}` holding exactly the same numbers in the same order. A model failure answers 500, which HolyArrs retries.
- `GET /v1/models` lists the one model id, `mt`. `GET /healthz` answers `{"ok":true}`.
- No key: the NetworkPolicy admits only HolyArrs. Every request logs one JSON line (language, lines, segments sent to the model, lines kept as they are, status, ms), and no subtitle text.

## How lines are handled (`seg.py`)

- Numbering is one to one: each input line gives one output line, and lines are never merged or split.
- An all-caps line of 3 words or fewer is a sign or title and is kept as it is. The models half-translated these ("FOOL NIGHT" became "FOOL ΝΥΧΤΑ"). A short shouted line such as "NO!" therefore stays in English too.
- Each row that starts with a dash is its own speaker. Other rows are joined, split into sentences, translated one sentence at a time, and re-split into the original number of rows. Sentence by sentence matters: given two sentences at once, these models often drop one.
- A leading ASS override such as `{\an8}` and `<i>` around the whole cue are kept. Tags inside a line (part-line italics, `<font>`) are dropped.
- The same text is translated once per request. Names are not protected; the models may transliterate them.
- A sentence the model answers with nothing (karaoke syllables such as "u" or "r") keeps its source text, inside dialogue rows too. HolyArrs treats an empty line as missing, asks for it again, and fails the whole file after 8 calls that bring back nothing.

## Build and tests

`Dockerfile` downloads both models at their pinned commits, converts them to CTranslate2 int8 in the build stage (old pickle checkpoints are loaded only there), and copies only the converted models into the runtime image, which has no torch, network access or credentials. The build runs `seg.py`'s checks, `test_server.py` (HolyArrs 1.4.8's exact prompt and request against the server, numbers checked one to one, a fake model) and `server.py --selftest` (the real models on 3 lines). `build-mt-translate.yml` then boots the image read-only and sends one HolyArrs-shaped request in each language before publishing `ghcr.io/spyrospsarras/mt-translate:<commit>` and `:latest`, the tag Renovate follows for the digest pin.

To move a model, change its commit in `build_models.py`, rebuild, and compare a few episodes against the current image before pinning the new digest.
