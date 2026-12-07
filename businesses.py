"""Per-business config: one JSON file per client in businesses/<slug>.json.

Pick a business for a call, in this order: the job/room metadata (`{"business": "<slug>"}`), the dialled
number (SIP attribute `sip.trunkPhoneNumber` matched to a file's `phone_number`), else:
- a phone (SIP) call to a number no business owns gets UNMATCHED: a neutral "take a message for the business" receptionist,
  never the demo business (a real caller must never hear "Ridgeline Plumbing"), logged loudly by the caller;
- a web/test call with nothing to go on gets DEFAULT (the demo), as before.
"""
import glob, json, logging, os, re

log = logging.getLogger("receptionist")

DIR = os.environ.get("BUSINESSES_DIR") or os.path.join(os.path.dirname(__file__), "businesses")     # BUSINESSES_DIR: test runs keep their businesses apart
DEFAULT = "ridgeline-plumbing"


def load_business(slug: str) -> dict:
    with open(os.path.join(DIR, f"{os.path.basename(slug)}.json")) as f:
        b = json.load(f)
    b.setdefault("slug", slug)
    return b


def all_businesses() -> list[dict]:
    return [load_business(os.path.basename(p)[:-5]) for p in sorted(glob.glob(os.path.join(DIR, "*.json")))]


def _digits(n: str) -> str:
    return "".join(c for c in (n or "") if c.isdigit())[-9:]   # compare the last 9 digits: +61 3 9xxx xxxx == 03 9xxx xxxx


def by_number(number: str) -> dict | None:
    d = _digits(number)
    if not d:
        return None
    return next((b for b in all_businesses() if b.get("phone_number") and _digits(b["phone_number"]) == d), None)


UNMATCHED_SLUG = "unmatched"


def unmatched_business() -> dict:
    """The safe fallback for a phone call to a number no business file owns: no name, no owner, no prices, no promises.
    It takes a message "for the business"; the record goes to calls/ under the slug 'unmatched' (and an alert file)."""
    return {
        "slug": UNMATCHED_SLUG, "unmatched": True,
        "name": "the business", "owner": "the team", "owner_mobile": "", "trade": "local", "area": "Melbourne",
        "receptionist_name": "",
        "greeting": "Hi, thanks for calling. Nobody can get to the phone right now, but I can take a message. Who's calling?",
        "hours": {"text": "Not known. Don't say when they're open; say the team will call back as soon as they can.",
                  "open": "00:00", "close": "23:59", "open_days": [0, 1, 2, 3, 4, 5, 6], "timezone": "Australia/Melbourne"},
        "services": "Not known. Don't say what they do or don't do; just take a message.",
        "prices": {"callout": "Not known: never give a price."},
        "not_done": "not known",
        "urgent": [],           # nobody to put through: always take a message
        "faqs": [],
        "notify": {"push": False},
        "missed_call_textback": "Sorry we missed your call. We'll call you back as soon as we can.",
    }


def pick_business(metadata: str = "", dialled: str = "", is_phone: bool = False) -> dict:
    """is_phone: the caller is a SIP (phone) participant. A phone call that matches no business gets the neutral
    UNMATCHED receptionist, never the demo."""
    for raw in (metadata,):
        try:
            slug = json.loads(raw).get("business") if raw else None
        except (ValueError, AttributeError):
            slug = None
        if slug and os.path.exists(os.path.join(DIR, f"{os.path.basename(slug)}.json")):
            return load_business(slug)
    b = by_number(dialled)
    if b:
        return b
    if is_phone or dialled:
        log.error("UNMATCHED DIALLED NUMBER %r: no business has this phone_number; answering as a neutral message-taker "
                  "(not the demo). Set phone_number in that business's file.", dialled or "(none)")
        return unmatched_business()
    return load_business(DEFAULT)


# ---- opening hours -------------------------------------------------------------------------------------------
import datetime
from zoneinfo import ZoneInfo

# The phone greeting is kept as a template and filled in at call time, so renaming the receptionist or the business in
# Settings changes what callers hear with no stale "this is Jessa" text saved. A custom greeting may use
# the same {business} and {name} placeholders.
DEFAULT_GREETING = "Hi, thanks for calling {business}, this is {name}, how can I help?"
OLD_DEFAULT_GREETINGS = ("Hi, {business}, this is {name}, how can I help?",)   # saved by the greeting card before 2026-11-24


# The old default ("Hi, {business}, this is {name}, how can I help?") however it was saved: filled in with any names, as the old
# greeting card and the chat's set_greeting did, with a comma or a full stop, in any case.
_OLD_DEFAULT_SHAPE = re.compile(r"hi[,!]?\s+.{1,80}?[,.]\s+this is\s+.{1,40}?[,.]\s+how can i help( you)?( today)?\s*[?.!]?", re.I)


def _filled_old_default(g: str) -> bool:
    """g is an old default as it was saved: filled in with the business and receptionist names of the day. Matched by its
    shape, not by today's names: a business or receptionist renamed since still has the old names baked in, and comparing
    with today's names missed it, so callers heard the old default word for word ("Hi, Hartwell, this is TradieRing, how can
    I help?", a test call, 2026-11-25) with no "thanks for calling"."""
    return bool(_OLD_DEFAULT_SHAPE.fullmatch(g.strip()))


def greeting_template(b: dict) -> str:
    """The business's greeting as a template: its own words, or DEFAULT_GREETING when none is saved or what's saved is an
    old default, as a template or filled in with any names (so those businesses move to the new default with no stored data
    changed). Anything else the tradie wrote is kept exactly."""
    g = (b.get("greeting") or "").strip()
    if not g or g in OLD_DEFAULT_GREETINGS or _filled_old_default(g):
        return DEFAULT_GREETING
    return g


def fill_greeting(template: str, business: str, name: str) -> str:
    return template.replace("{business}", business).replace("{name}", name)


def greeting(b: dict, name: str | None = None) -> str:
    """What callers hear first. name: the receptionist's name (default: the business's, else Jessa)."""
    return fill_greeting(greeting_template(b), b.get("name", ""), name or b.get("receptionist_name") or "Jessa")


DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def now_local(b: dict, now: datetime.datetime | None = None) -> datetime.datetime:
    tz = ZoneInfo(b["hours"].get("timezone", "Australia/Melbourne"))
    return (now or datetime.datetime.now(tz)).astimezone(tz)


def _hm(s: str) -> datetime.time:
    return datetime.time.fromisoformat(s)


def is_day_off(b: dict, day: datetime.date) -> bool:
    """A one-off day the tradie said they're off (set from the TradieRing chat: b['days_off'] = [{'date': 'YYYY-MM-DD'}])."""
    return any(x.get("date") == day.isoformat() for x in b.get("days_off", []))


def open_status(b: dict, now: datetime.datetime | None = None) -> dict:
    """{'open': bool, 'callback': 'later today' | 'first thing tomorrow' | 'first thing Monday', 'next_open': str}"""
    h, n = b["hours"], now_local(b, now)
    start, end = _hm(h["open"]), _hm(h["close"])
    is_open = n.weekday() in h["open_days"] and start <= n.time() < end and not is_day_off(b, n.date())
    if is_open:
        return {"open": True, "callback": "later today", "next_open": "now"}
    day = n.date()
    if n.weekday() in h["open_days"] and n.time() < start and not is_day_off(b, day):
        nxt = day                                   # before opening today
    else:
        nxt = day + datetime.timedelta(days=1)
        while nxt.weekday() not in h["open_days"] or is_day_off(b, nxt):
            nxt += datetime.timedelta(days=1)
    if nxt == day:
        callback = "first thing this morning"
    elif nxt == day + datetime.timedelta(days=1):
        callback = "first thing tomorrow"
    else:
        callback = f"first thing {DAYS[nxt.weekday()]}"
    return {"open": False, "callback": callback, "next_open": f"{DAYS[nxt.weekday()]} {h['open']}"}


def normalise_au_number(n: str) -> str:
    """'412345678' / '+61 412 345 678' / '0412345678' -> '0412 345 678'; anything unrecognised is returned as given."""
    d = "".join(c for c in n if c.isdigit())
    if d.startswith("61") and len(d) == 11:
        d = "0" + d[2:]
    elif len(d) == 9 and d[0] in "234578":
        d = "0" + d
    if len(d) == 10 and d.startswith("04"):
        return f"{d[:4]} {d[4:7]} {d[7:]}"
    if len(d) == 10 and d[:2] in ("02", "03", "07", "08"):
        return f"{d[:2]} {d[2:6]} {d[6:]}"
    return n
