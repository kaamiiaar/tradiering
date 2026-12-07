"""What a tradie offers, as a list (2026-11-26: "we need to include more information on the services user provides ...
later on we will make this generic and modular, so ai also knows what services that tradie offers").

The business file keeps two fields:
- "service_list": the structured list, [{"name": "Carpet", "note": "supply and install", "on": true}, ...]. The app's Services
  screen (GET/POST /app/services) edits it. "on": false keeps a service in the list but Jessa treats it as not offered.
- "services": the old one-line string, kept in step (the names that are on, with their notes) so everything that still reads it
  (prompt.py, the chat's get_settings, the prices card, example_bank.trade_of) keeps working.
An old business with only the string is read as a list (split on commas), so nothing needs migrating first.

Starter lists per trade live in STARTERS, keyed by example_bank's trade keys (plumber, electrician, flooring, ...): add a trade
by adding its list. Only flooring has one so far.
"""
import re

MAX_ITEMS = 40
NAME_MAX = 60
NOTE_MAX = 80
# The placeholders a new business starts with (settings.new_business) and the unmatched fallback: not real services.
_PLACEHOLDER = re.compile(r"^(general .* work|nothing listed yet|not known\b.*)$", re.I)

# Starter lists per trade (example_bank.TRADES keys). Short names a caller would say, notes only where they help Jessa.
STARTERS: dict[str, list[dict]] = {
    "flooring": [
        {"name": "Carpet", "note": "supply and install"},
        {"name": "Luxury vinyl plank", "note": "supply and install"},
        {"name": "Sheet vinyl", "note": "supply and install"},
        {"name": "Timber flooring", "note": "supply and install"},
        {"name": "Hybrid flooring", "note": "supply and install"},
        {"name": "Laminate", "note": "supply and install"},
        {"name": "Rugs", "note": ""},
        {"name": "Window furnishings", "note": "blinds and curtains"},
        {"name": "Free measure and quote", "note": "in your home"},
    ],
}


class ServicesError(ValueError):
    """Raised with a message that is safe to show the tradie."""


def _txt(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip(" .,;")[:n].strip()


def clean(items) -> list[dict]:
    """Validate a list from the app (or a starter): [{name, note?, on?}] -> [{name, note, on}], blank names dropped, duplicates
    (by name, any case) merged into the first."""
    if not isinstance(items, list):
        raise ServicesError("Services should be a list.")
    out, seen = [], set()
    for it in items:
        if isinstance(it, str):
            it = {"name": it}
        if not isinstance(it, dict):
            raise ServicesError("Each service needs a name.")
        name = _txt(it.get("name"), NAME_MAX + 1)
        if not name:
            continue
        if len(name) > NAME_MAX:
            raise ServicesError(f"'{name[:30]}…' is too long for a service name ({NAME_MAX} characters at most).")
        note = _txt(it.get("note"), NOTE_MAX + 1)
        if len(note) > NOTE_MAX:
            raise ServicesError(f"The note on {name} is too long ({NOTE_MAX} characters at most).")
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append({"name": name, "note": note, "on": it.get("on", True) is not False})
    if len(out) > MAX_ITEMS:
        raise ServicesError(f"That's too many services ({MAX_ITEMS} at most).")
    return out


def from_text(text: str) -> list[dict]:
    """The old one-line string ("Carpet (supply and install), laminate") as a list. Placeholders give an empty list."""
    out = []
    for part in re.split(r",|;|\n", text or ""):
        part = part.strip(" .")
        if not part or _PLACEHOLDER.match(part):
            continue
        m = re.fullmatch(r"(.+?)\s*\((.+)\)", part)
        name, note = (m[1], m[2]) if m else (part, "")
        out.append({"name": name, "note": note, "on": True})        # as written: keyterms keep their case
    try:
        return clean(out)
    except ServicesError:
        return clean(out[:MAX_ITEMS])


def items(b: dict) -> list[dict]:
    """Every service on the business (on and off), from service_list, else read from the old string."""
    if isinstance(b.get("service_list"), list):
        try:
            return clean(b["service_list"])
        except ServicesError:
            return []
    return from_text(b.get("services") if isinstance(b.get("services"), str) else "")


def offered(b: dict) -> list[dict]:
    return [x for x in items(b) if x["on"]]


def names(b: dict) -> list[str]:
    """The names of what's offered, for speech-to-text keyterms and the website."""
    return [x["name"] for x in offered(b)]


def to_text(lst: list[dict]) -> str:
    """The list back as the old one-line string (only what's on)."""
    return ", ".join(f"{x['name']} ({x['note']})" if x.get("note") else x["name"] for x in lst if x.get("on", True))


def starters(trade_key: str) -> list[dict]:
    return [{**x, "on": True} for x in STARTERS.get(trade_key or "", [])]


def suggestions(b: dict) -> list[dict]:
    """The starter list for this business's trade, less what it already has (any case)."""
    import example_bank
    have = {x["name"].lower() for x in items(b)}
    return [x for x in starters(example_bank.trade_of(b)) if x["name"].lower() not in have]


def set_list(b: dict, lst) -> list[dict]:
    """Save a whole list on the business dict (in memory): service_list plus the old string kept in step."""
    lst = clean(lst)
    b["service_list"] = lst
    b["services"] = to_text(lst) or f"general {b.get('trade') or 'trades'} work"
    return lst


def merge_text(b: dict, text: str) -> list[dict]:
    """The old string was set (the chat's set_services tool, the prices card): names in it are on (with its notes, else the
    note they had), names it dropped stay in the list but off, new names are added. Keeps the string exactly as given."""
    new = from_text(text)
    cur = items(b) if isinstance(b.get("service_list"), list) else []
    by = {x["name"].lower(): x for x in new}
    out = []
    for x in cur:
        n = by.pop(x["name"].lower(), None)
        out.append({**x, "on": True, "note": n["note"] or x["note"]} if n else {**x, "on": False})
    out += [x for x in new if x["name"].lower() in by]
    b["service_list"] = clean(out[:MAX_ITEMS])
    return b["service_list"]


def prompt_block(b: dict, owner: str) -> str:
    """The lines the phone prompt gets about what the business does. Empty when there's no real list (the caller then gets the
    trade, as before)."""
    on = offered(b)
    if not on:
        return ""
    lst = "; ".join(f"{x['name']} ({x['note']})" if x["note"] else x["name"] for x in on)
    return (f"SERVICES (what {b['name']} does; only if they ask): {lst}.\n"
            f"- \"What do you do?\": name two or three of these in one short sentence, never read out the whole list.\n"
            f"- \"Do you do X?\": if X is on the list (or plainly part of something on it), say yes in a few words and carry on with "
            f"the form. If it isn't on the list, don't say yes and don't say no: say {owner} will let them know on the call back, "
            f"and carry on with the form.")
