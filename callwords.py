"""The words a tradie reads about one call, used by the SMS summary (notify.summary_text).

    headline   "Sam called about a leak" (caller's first name + a 2-4 word job from the saved problem), "New call about a leak" (no name),
               "Sam called" (no job taken), "Missed call from 0412 345 678" (hung up before saying anything). "Urgent: " in front for an
               emergency or a put-through.
    where_when "Under the kitchen sink in Reservoir. Wants a call today." (the rest of the problem, the suburb, the callback time)

Only what Jessa saved (record["job"], record["caller_number"]); nothing is made up, and a part that wasn't taken is left out.
"""
import re

QUOTE_RE = re.compile(r"\b(quot(e|es|ed|ing)|measure|estimate|how much|price|pricing|cost)\b", re.I)


def wants_quote(r: dict) -> bool:
    j = r.get("job") or {}
    return bool(QUOTE_RE.search(" ".join(str(j.get(k) or "") for k in ("problem", "notes"))))

# Where the short job ends and the detail starts: "Leak | under the kitchen sink", "Hot water system | not working".
_CUT = re.compile(r"\s*(?:[,.;:()]|\s-\s|\b(?:under|in|at|on|behind|near|from|since|that|which|who|when|because|not|isn't|is|are|was|keeps?|"
                  r"has|have|needs?|wants?|won't|doesn't|for|outside|inside|upstairs|downstairs|after|before)\b)", re.I)
_NO_ARTICLE = {"a", "an", "the", "some", "my", "his", "her", "their", "our", "no", "new", "general"}
_MASS = {"water", "damage", "plumbing", "painting", "tiling", "flooring", "rubbish", "power", "work", "wiring", "electrical", "maintenance",
         "fencing", "decking", "carpentry", "landscaping", "gardening", "cleaning", "guttering", "roofing", "concreting", "plastering"}


def _first(name: str) -> str:
    w = (name or "").strip().split()
    return w[0][:1].upper() + w[0][1:] if w else ""


def _split(problem: str) -> tuple[str, str]:
    """('a leak', 'Under the kitchen sink') from 'Leak under the kitchen sink'. ('', '') for nothing usable."""
    p = re.sub(r"\s+", " ", (problem or "").strip())
    if not p:
        return "", ""
    m = _CUT.search(p, 1)
    head, rest = (p[:m.start()], p[m.start():]) if m else (p, "")
    words = head.split()
    if not words or len(words) > 4:                          # too long to be a short job: say no more than we can say plainly
        return "", p
    if not (len(words[0]) > 1 and words[0].isupper()):       # keep acronyms (AC, HWS) as they are
        words[0] = words[0].lower()
    if words[0] not in _NO_ARTICLE and not words[-1].lower().endswith("s") and words[-1].lower() not in _MASS:
        words.insert(0, "an" if words[0][0] in "aeiou" else "a")
    rest = rest.strip(" ,.;:-()")
    return " ".join(words), (rest[:1].upper() + rest[1:]) if rest else ""


def job_phrase(record: dict) -> str:
    """'a leak', 'a quote', 'blocked drains' or '' when no job was taken."""
    j = record.get("job") or {}
    if not j:
        return ""
    if wants_quote(record):
        return "a quote"
    return _split(j.get("problem", ""))[0] or "a job"


def number(record: dict) -> str:
    from businesses import normalise_au_number
    n = (record.get("job") or {}).get("callback_number") or record.get("caller_number") or ""
    return normalise_au_number(n) if any(c.isdigit() for c in n) else ""


def urgent(record: dict) -> bool:
    return bool(record.get("transfer")) or (record.get("job") or {}).get("urgency") in ("emergency", "urgent")


def headline(record: dict) -> str:
    j = record.get("job") or {}
    name, job = _first(j.get("name", "")), job_phrase(record)
    if job:
        h = f"{name} called about {job}" if name else f"New call about {job}"
    elif name:
        h = f"{name} called"
    elif not (record.get("summary") or "").strip() and not any(t.get("role") == "caller" for t in record.get("transcript") or []):
        n = number(record)
        h = f"Missed call from {n}" if n else "Missed call from a private number"
    else:
        h = "New call"
    return ("Urgent: " + h) if urgent(record) else h


def where_when(record: dict) -> str:
    """The second line: the detail of the job, where, and when they want a call. '' when none of it was taken."""
    j = record.get("job") or {}
    problem = re.sub(r"\s+", " ", (j.get("problem") or "").strip())
    rest = problem if wants_quote(record) or (problem and not _split(problem)[0]) else _split(problem)[1]
    suburb = (j.get("suburb") or "").strip()
    place = re.match(r"(under|in|at|on|behind|near|from|outside|inside|upstairs|downstairs)\b", rest, re.I)
    if rest and suburb and place:
        parts = [f"{rest} in {suburb}"]                        # "Under the kitchen sink in Reservoir."
    else:
        parts = [x for x in (rest, f"In {suburb}" if suburb else "") if x]      # "Not working. In Coburg."
    when = (j.get("callback_time") or "").strip()
    if when:
        parts.append(f"Wants a call {when}")
    if record.get("transfer"):
        parts.append("Put through to you")
    return " ".join(p.rstrip(".") + "." for p in parts)
