"""Victorian suburbs (data/vic_suburbs.tsv, from Matthew Proctor's public postcode list; scripts/build_vic_suburbs.py).

Two uses (2026-11-26, after Deepgram heard "Carlton" as "Carson" on a live call):
- fix(): after the call, the job's suburb is checked against the list. A near-miss ("Carson") becomes the real suburb
  ("Carlton") only when there's one clear match and the transcript shows the word was said as a place; the caller's
  name is never "fixed". The original goes in the job's notes, so nothing is lost.
  With SUBURB_HINT=1, a word that isn't close in spelling but clearly sounds like one suburb is fixed too (soundalike.py).
- near(): the suburbs closest to the ones a business lists, for the listening word list (providers.stt_keyterms).
"""
from __future__ import annotations

import difflib, math, os, re

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "vic_suburbs.tsv")
METRO_CUTOFF = 0.75        # a near-miss of a Greater Melbourne suburb ("Carson" -> Carlton is 0.77)
STATE_CUTOFF = 0.86        # stricter for the rest of Victoria: lots of small towns with similar names
MARGIN = 0.04              # the best match must beat the next one by this much

_rows: dict[str, tuple[str, bool, float, float]] | None = None


def _key(s: str) -> str:
    s = re.sub(r"[^a-z ]", " ", (s or "").lower().replace("'", ""))
    s = re.sub(r"\bsaint\b", "st", s)
    s = re.sub(r"\bmt\b", "mount", s)
    return " ".join(s.split())


def rows() -> dict[str, tuple[str, bool, float, float]]:
    """key -> (name, in Greater Melbourne, lat, lon)."""
    global _rows
    if _rows is None:
        out = {}
        with open(PATH, encoding="utf-8") as f:
            for line in f:
                if line.startswith("#") or not line.strip():
                    continue
                name, _pc, lat, lon, metro = line.rstrip("\n").split("\t")
                k = _key(name)
                if k not in out or (metro == "1" and not out[k][1]):
                    out[k] = (name, metro == "1", float(lat), float(lon))
        _rows = out
    return _rows


def canonical(s: str) -> str:
    """The suburb's proper name when it's a real Victorian suburb ("st kilda" -> "St Kilda"), else ""."""
    r = rows().get(_key(s))
    return r[0] if r else ""


def matches(s: str, metro_only: bool = True, n: int = 3) -> list[tuple[str, float]]:
    """The closest suburb names with their similarity (0..1), best first."""
    k = _key(s)
    if not k:
        return []
    pool = [key for key, r in rows().items() if r[1] or not metro_only]
    out = [(rows()[c][0], difflib.SequenceMatcher(None, k, c).ratio()) for c in difflib.get_close_matches(k, pool, n=n, cutoff=0.5)]
    return sorted(out, key=lambda x: -x[1])


_PLACE_WORDS = re.compile(r"\b(in|at|from|near|around|actually|not|suburb|live|living|based|out|over|up|down|job's|it's)\b", re.I)
_ASKED_PLACE = re.compile(r"suburb|where|area|address|located", re.I)


def said_as_place(word: str, transcript: list[dict]) -> bool:
    """Whether a caller said `word` where a place fits: next to "in", "from", "actually ... not ...", or right after the
    receptionist asked where the job is."""
    rx = re.compile(rf"\b{re.escape(word)}\b", re.I)
    prev = ""
    for t in transcript or []:
        text = t.get("text") or ""
        if t.get("role") == "caller" and rx.search(text):
            if _PLACE_WORDS.search(text) or _ASKED_PLACE.search(prev):
                return True
        if t.get("role") != "caller":
            prev = text
    return False


def fix(suburb: str, caller_name: str = "", transcript: list[dict] | None = None) -> tuple[str, str]:
    """(the suburb to save, the original when it was changed, else ""). A real suburb is only tidied ("st kilda" -> "St Kilda").
    A near-miss is changed only when one suburb clearly matches, the word isn't the caller's name, and (given a transcript)
    the caller said it as a place."""
    s = " ".join((suburb or "").split())
    if not s or s.lower() in ("unknown", "not given", "n/a"):
        return s, ""
    c = canonical(s)
    if c:
        return c, ""
    if caller_name and _key(caller_name).split(" ")[0] in _key(s).split(" "):
        return s, ""                                    # never turn the caller's name into a suburb
    if transcript is not None and not said_as_place(s, transcript):
        return s, ""
    for metro_only, cutoff in ((True, METRO_CUTOFF), (False, STATE_CUTOFF)):
        m = matches(s, metro_only)
        if m and m[0][1] >= cutoff and (len(m) == 1 or m[0][1] - m[1][1] >= MARGIN):
            return m[0][0], s
        if m and m[0][1] >= cutoff:
            return s, ""                                # two suburbs are about as close: leave it for the tradie
    try:                                                # SUBURB_HINT=1: how it sounds ("Highville Bridge" -> Heidelberg)
        import soundalike
        if soundalike.ON():
            got = soundalike.likely(s, None, caller_name)
            if got and (len(got) == 1 or soundalike._family(got[0], got[1])):
                return got[0], s                        # one clear sound-alike (or it and its "West"): two different ones stay
    except Exception:
        pass
    return s, ""


# postcode-list localities that aren't suburbs people say (delivery centres, campuses, shopping centres)
_NOT_SUBURB = re.compile(r"\b(University|Centre|Rgh|Dc|Bc|Mc|Mail|Plaza|Hospital|Barracks|Delivery|Parliament|Road Central|Road Melbourne|"
                         r"Lpo|Business|Hq|Post|Pde|Gpo|Mall)\b", re.I)


def near(names: list[str], n: int = 40) -> list[str]:
    """The n suburbs closest to the middle of the given ones (the given ones not repeated), nearest first."""
    pts = [rows()[_key(x)] for x in names if _key(x) in rows()]
    if not pts:
        return []
    lat = sum(p[2] for p in pts) / len(pts)
    lon = sum(p[3] for p in pts) / len(pts)
    have = {_key(x) for x in names}
    cos = math.cos(math.radians(lat))
    by = sorted((r for k, r in rows().items() if k not in have and r[1] and not _NOT_SUBURB.search(r[0])),
                key=lambda r: (r[2] - lat) ** 2 + ((r[3] - lon) * cos) ** 2)
    out: list[str] = []
    for r in by:                    # "Reservoir East" -> Reservoir: the base word is what speech-to-text needs to expect
        m = re.fullmatch(r"(.+) (North|South|East|West|Central|Upper|Lower)", r[0])
        name = m.group(1) if m and _key(m.group(1)) in rows() else r[0]
        if _key(name) not in have and name not in out:
            out.append(name)
        if len(out) >= n:
            break
    return out
