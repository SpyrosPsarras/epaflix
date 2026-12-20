"""Turn one subtitle cue into MT segments and put the translations back.

MT models translate sentences, not layouts. Each row that starts with a dash
opens a new segment (a speaker); rows without one continue the current segment.
Every segment is translated as one sentence and re-split into its original row
count afterwards. Sentence-level models tend to drop one of two sentences in a
segment, so each sentence goes out alone and the results are rejoined. A
leading ASS override such as {\\an8} and whole-cue <i> wrapping are kept; other
tags drop.
"""
import re

_ASS = re.compile(r"^(\{\\[^}]*\})")
_TAG = re.compile(r"</?(?:i|b|u|font)[^>]*>", re.I)
# a speaker dash; a minus before a digit ("-10 degrees") is not one
_DASH = re.compile(r"^\s*[-–—](?!\d)\s*")
# a sentence ends at . ! ? or …, maybe then a closing quote or bracket, before a
# space and an upper-case letter or opening quote
_SENT = re.compile(r"(?:(?<=[.!?…])|(?<=[.!?…][\"'”’)\]]))\s+(?=[\"'“‘¿¡(\[]?[A-Z])")
_ABBR = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|Jr|Sr|Prof|vs)\.$")


def sentences(text):
    out = []
    for part in _SENT.split(text):
        if out and _ABBR.search(out[-1]):
            out[-1] += " " + part
        else:
            out.append(part)
    return out or [text]


def plain(text):
    """Cue text without tags, ASS overrides or line breaks."""
    return " ".join(_TAG.sub("", re.sub(r"\{\\[^}]*\}", "", text)).split())


def is_sign(text):
    """An all-caps line of 3 words or fewer: a sign or title, kept as it is.

    MT half-translates these ("FOOL NIGHT" -> "FOOL ΝΥΧΤΑ").
    """
    p = plain(text)
    letters = [c for c in p if c.isalpha()]
    return bool(letters) and not any(c.islower() for c in letters) and len(p.split()) <= 3


def _wrapped(s):
    """Exactly one <i>...</i> around all of s."""
    s = s.strip().lower()
    return s.startswith("<i>") and s.endswith("</i>") and s.count("<i>") == 1 and s.count("</i>") == 1


def split_cue(text):
    """Return (segments, plan) for one cue's text (rows joined by \\n)."""
    prefix = ""
    m = _ASS.match(text)
    if m:
        prefix, text = m.group(1), text[m.end():]
    rows = [r for r in text.split("\n") if r.strip()]
    # "rows": each row wrapped on its own; "whole": one wrapper around the cue
    italic = None
    if rows and all(_wrapped(r) for r in rows):
        italic = "rows"
    elif _wrapped(text):
        italic = "whole"
    groups = []  # [dash, rows, words]
    for r in (_TAG.sub("", r).strip() for r in rows):
        if _DASH.match(r) or not groups:
            groups.append([bool(_DASH.match(r)), 1, [_DASH.sub("", r)]])
        else:
            groups[-1][1] += 1
            groups[-1][2].append(r)
    parts = [sentences(" ".join(g[2])) for g in groups] or [[""]]
    segs = [s for p in parts for s in p]
    return segs, {"prefix": prefix, "italic": italic, "groups": [(g[0], g[1]) for g in groups] or [(False, 1)],
                  "sentences": [len(p) for p in parts]}


def _balance(text, n):
    """Split text into n rows at word gaps nearest to equal length."""
    words = text.split()
    if n <= 1 or len(words) < n:
        return [text]
    out, rest = [], words
    for left in range(n, 1, -1):
        target = len(" ".join(rest)) / left
        best, best_d = 1, None
        for i in range(1, len(rest) - left + 2):
            d = abs(len(" ".join(rest[:i])) - target)
            if best_d is None or d < best_d:
                best, best_d = i, d
        out.append(" ".join(rest[:best]))
        rest = rest[best:]
    out.append(" ".join(rest))
    return out


def merge_cue(plan, translations):
    """Rebuild cue text from the translated segments."""
    rows, joined, i = [], [], 0
    for k in plan["sentences"]:
        joined.append(" ".join(_DASH.sub("", t.strip()) for t in translations[i:i + k]))
        i += k
    for (dash, n), t in zip(plan["groups"], joined):
        # subtitle-trained models add their own dash; the source decides
        part = _balance(_DASH.sub("", t.strip()), n)
        if dash:
            part[0] = "- " + part[0]
        rows.extend(part)
    if plan["italic"] == "rows":
        rows = [f"<i>{r}</i>" for r in rows]
    out = "\n".join(rows)
    if plan["italic"] == "whole":
        out = f"<i>{out}</i>"
    return plan["prefix"] + out


if __name__ == "__main__":
    s, p = split_cue("- I have a lot of work.\n- It's Christmas.")
    assert s == ["I have a lot of work.", "It's Christmas."]
    assert merge_cue(p, ["Α", "- Β"]) == "- Α\n- Β"
    assert merge_cue(split_cue("I heard you.")[1], ["- Σε άκουσα."]) == "Σε άκουσα."
    s, p = split_cue("It's Christmas.\n- Yeah.")
    assert s == ["It's Christmas.", "Yeah."], s
    assert merge_cue(p, ["Είναι Χριστούγεννα.", "Ναι."]) == "Είναι Χριστούγεννα.\n- Ναι."
    s, p = split_cue("{\\an8}<i>So you'll stay in Sweden</i>\n<i>on Christmas Day?</i>")
    assert s == ["So you'll stay in Sweden on Christmas Day?"]
    out = merge_cue(p, ["Δηλαδή θα μείνεις στη Σουηδία τα Χριστούγεννα;"])
    assert out.startswith("{\\an8}<i>") and out.count("\n") == 1 and out.count("<i>") == 2, out
    s, p = split_cue("- I'm trying to figure out\nif I ever really thought")
    assert s == ["I'm trying to figure out if I ever really thought"]
    assert merge_cue(p, ["Προσπαθώ να καταλάβω αν σκέφτηκα ποτέ"]).startswith("- ")
    assert merge_cue(split_cue("Right.")[1], ["Εντάξει."]) == "Εντάξει."
    s, p = split_cue("- A one\ntwo\n- B")
    assert s == ["A one two", "B"] and merge_cue(p, ["x y", "z"]) == "- x\ny\n- z"
    # one <i> around a two-row cue survives an identity round trip
    s, p = split_cue("<i>Hello there.\nHow are you?</i>")
    assert merge_cue(p, s) == "<i>Hello there.\nHow are you?</i>", merge_cue(p, s)
    s, p = split_cue("<i>Hello there.</i>\n<i>How are you?</i>")
    assert merge_cue(p, s) == "<i>Hello there.</i>\n<i>How are you?</i>"
    assert split_cue("<i>A</i> and <i>B</i>")[1]["italic"] is None
    # a negative number is not a speaker dash, in the source or in the model's answer
    s, p = split_cue("-10 degrees is cold.")
    assert s == ["-10 degrees is cold."] and merge_cue(p, ["-10 βαθμοί."]) == "-10 βαθμοί."
    s, p = split_cue("- It's -10 outside.\n- Brr.")
    assert s == ["It's -10 outside.", "Brr."] and merge_cue(p, s) == "- It's -10 outside.\n- Brr."
    assert sentences('He said, "Stay." Then he left.') == ['He said, "Stay."', "Then he left."]
    assert sentences("(He left.) She stayed.") == ["(He left.)", "She stayed."]
    s, p = split_cue("I'm gonna go grab something\nto eat. You want to come?")
    assert s == ["I'm gonna go grab something to eat.", "You want to come?"], s
    assert merge_cue(p, ["Πάω να φάω.", "Έρχεσαι;"]) == "Πάω να φάω.\nΈρχεσαι;"
    assert sentences("Ask Mr. Smith. He knows.") == ["Ask Mr. Smith.", "He knows."]
    assert sentences("Wait... what?") == ["Wait... what?"]
    assert is_sign("FOOL NIGHT") and is_sign("{\\an8}<i>TRANSFLORA MEDICAL</i>")
    assert not is_sign("Fool Night") and not is_sign("WE HAVE HAD ENOUGH OF THIS") and not is_sign("...")
    print("seg ok")
