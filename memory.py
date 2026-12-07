"""Returning-caller memory: a short note per caller, per tradie, so a returning customer doesn't repeat themselves.

Keyed by (business slug, the caller's number in E.164). One row per caller in calls/memory.db (SQLite, customer data, gitignored
with calls/). Read at call start (a local SQLite lookup, well under a millisecond, no model call before Jessa speaks), written
after the call from the saved job plus the caller facts the post-call summary call already returns (callrecord.py; no second
model call). Withheld or private numbers get no memory. The tradie can see and delete notes
(get, forget, forget_all); a caller who asks to be forgotten is deleted through the `forget_caller` tool.

Only facts the caller gave about themselves and the job: name, address or suburb, short job lines, preferences or constraints
("only free after 5", "prefers Mandarin", "has a dog"). Nothing sensitive beyond the job (see FACT_RULES and _sensitive()).
CALLER_MEMORY=0 switches it all off.
"""
import contextlib, datetime, json, os, re, sqlite3
from zoneinfo import ZoneInfo

MAX_JOBS = 5           # newest first
MAX_PREFS = 6
MAX_LINE = 80          # characters per job line or preference
MAX_NOTE = 1200        # characters of JSON per caller, all in
TZ = ZoneInfo("Australia/Melbourne")
WITHHELD = {"anonymous", "private", "restricted", "unknown", "unavailable", "withheld", "blocked", "none", "null"}

_SENSITIVE = re.compile(
    r"\b(password|passcode|pin\b|credit card|card number|cvv|bank|bsb|account number|tax file|tfn|medicare|passport|licence number|"
    r"driver'?s licence|date of birth|dob|centrelink|diagnos|cancer|pregnan|disabilit|depress|anxiety|medication|hiv|religio|"
    r"sexual|criminal|parole|visa status|salary|income|debt|divorce)", re.I)
_LONG_DIGITS = re.compile(r"\d[\d \-]{6,}\d")       # card, account and phone numbers: never kept in a note line


def enabled() -> bool:
    return os.environ.get("CALLER_MEMORY", "1") != "0"


def skipped(number: str) -> bool:
    """CALLER_MEMORY_SKIP: comma list of numbers always treated as a new caller, never remembered (testing;
    2026-11-26: "for just my number, every time treat me as new customer pls for testing")."""
    n = e164(number)
    return bool(n) and n in {e164(x) for x in os.environ.get("CALLER_MEMORY_SKIP", "").split(",") if x.strip()}


def db_path() -> str:
    if os.environ.get("CALLER_MEMORY_DB"):
        return os.environ["CALLER_MEMORY_DB"]
    import callrecord                                # lazily: callrecord imports this module (and tests move callrecord.CALLS)
    return os.path.join(callrecord.CALLS, "memory.db")


def e164(number: str) -> str:
    """The caller's number in E.164 ('+61412345678'), or '' when it's withheld, private or not a phone number."""
    s = (number or "").strip().lower()
    for p in ("tel:", "sip:", "sips:"):
        if s.startswith(p):
            s = s[len(p):]
    s = s.split("@", 1)[0].split(";", 1)[0]
    if not s or s in WITHHELD:
        return ""
    plus = s.startswith("+")
    d = "".join(c for c in s if c.isdigit())
    if not d or not d.strip("0"):
        return ""
    if plus:
        pass
    elif d.startswith("0011"):
        d = d[4:]                                    # Australian international prefix
    elif d.startswith("00"):
        d = d[2:]
    elif d.startswith("61") and len(d) == 11:
        pass
    elif d.startswith("0") and len(d) == 10:
        d = "61" + d[1:]                             # Australian national format
    elif len(d) == 9 and d[0] in "23478":
        d = "61" + d
    else:
        return ""
    return "+" + d if 8 <= len(d) <= 15 else ""


# ---- storage -------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def _db():
    """A connection that commits on success and is always closed."""
    c = _connect()
    try:
        with c:
            yield c
    finally:
        c.close()


def _connect() -> sqlite3.Connection:
    path = db_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    c = sqlite3.connect(path, timeout=5)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE IF NOT EXISTS caller_memory (business TEXT NOT NULL, number TEXT NOT NULL, note TEXT NOT NULL, "
              "updated_at TEXT NOT NULL, PRIMARY KEY (business, number))")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return c


def get(slug: str, number: str) -> dict | None:
    """The note for this caller, or None (withheld number, nothing remembered, memory off, or the store can't be read)."""
    n = e164(number)
    if not (enabled() and slug and n) or skipped(number):
        return None
    try:
        with _db() as c:
            row = c.execute("SELECT note FROM caller_memory WHERE business=? AND number=?", (slug, n)).fetchone()
        return json.loads(row[0]) if row else None
    except (sqlite3.Error, ValueError):
        return None                                  # never hold up a call over memory


def put(slug: str, number: str, note: dict) -> None:
    n = e164(number)
    if not (slug and n):
        return
    with _db() as c:
        c.execute("INSERT INTO caller_memory (business, number, note, updated_at) VALUES (?,?,?,?) "
                  "ON CONFLICT(business, number) DO UPDATE SET note=excluded.note, updated_at=excluded.updated_at",
                  (slug, n, json.dumps(note, ensure_ascii=False), datetime.datetime.now(datetime.timezone.utc).isoformat()))


def forget(slug: str, number: str) -> bool:
    """Delete what's remembered about this caller. True if there was something."""
    n = e164(number)
    if not (slug and n):
        return False
    with _db() as c:
        return c.execute("DELETE FROM caller_memory WHERE business=? AND number=?", (slug, n)).rowcount > 0


def forget_all(slug: str) -> int:
    with _db() as c:
        return c.execute("DELETE FROM caller_memory WHERE business=?", (slug,)).rowcount


def list_for(slug: str) -> list[dict]:
    """Every remembered caller for this business, most recent call first: [{number, ...note}]."""
    if not os.path.exists(db_path()):
        return []
    with _db() as c:
        rows = c.execute("SELECT number, note FROM caller_memory WHERE business=? ORDER BY updated_at DESC", (slug,)).fetchall()
    return [{"number": n, **json.loads(note)} for n, note in rows]


def find(slug: str, first_name: str, suburb: str = "", exclude: str = "") -> list[dict]:
    """Past callers of this business with this first name (and, if given, this suburb), case-insensitive, not on the
    number `exclude`. For an existing customer calling from a new number (form_prompt.lookup_customer)."""
    first = (first_name or "").strip().split(" ")[0].lower()
    sub = " ".join((suburb or "").lower().split())
    if not (enabled() and slug and first):
        return []
    skip = e164(exclude)
    try:
        notes = list_for(slug)
    except (sqlite3.Error, ValueError):
        return []
    out = []
    for n in notes:
        name = (n.get("name") or "").strip().split(" ")[0].lower()
        subs = {" ".join((n.get("suburb") or "").lower().split())} | {" ".join((j.get("suburb") or "").lower().split()) for j in n.get("jobs") or []}
        same = any(o["_key"] == (name, (n.get("suburb") or "").lower()) for o in out)   # one customer on two numbers
        if name == first and (not sub or sub in subs) and n.get("number") != skip and not same:
            out.append({**n, "_key": (name, (n.get("suburb") or "").lower())})
    return [{k: v for k, v in o.items() if k != "_key"} for o in out]


# ---- building the note ---------------------------------------------------------------------------------------
def _sensitive(s: str) -> bool:
    return bool(_SENSITIVE.search(s) or _LONG_DIGITS.search(s))


def _line(s, cap: int = MAX_LINE) -> str:
    s = " ".join(str(s or "").split())
    if _sensitive(s):
        return ""
    return s if len(s) <= cap else s[:cap - 1].rsplit(" ", 1)[0] + "…"


def merge(old: dict | None, *, job: dict | None = None, facts: dict | None = None, when: datetime.date | None = None) -> dict:
    """The new note: the old one updated with this call's saved job (trusted first) and the caller facts from the summary call.
    Replaces fields instead of appending; jobs and preferences are capped, and the whole note stays under MAX_NOTE characters."""
    old, job, facts = dict(old or {}), job or {}, facts or {}
    when = when or datetime.datetime.now(TZ).date()
    pick = lambda key, cap: _line(job.get(key), cap) or _line(facts.get(key), cap)
    name = pick("name", 40) or old.get("name", "")
    suburb = pick("suburb", 40) or old.get("suburb", "")
    address = pick("address", 100)
    if not address and (not suburb or suburb.lower() == (old.get("suburb") or "").lower()):
        address = old.get("address", "")             # a new suburb without a new address: the old address was somewhere else
    jobs = list(old.get("jobs") or [])
    what = _line(job.get("problem")) or _line(facts.get("job"))
    if what:
        entry = {"date": when.isoformat(), "what": what, "suburb": suburb}
        if jobs and jobs[0].get("date") == entry["date"] and jobs[0].get("what", "").lower() == what.lower():
            jobs[0] = entry                          # the same job again today: replace, don't stack
        else:
            jobs.insert(0, entry)
    prefs = facts.get("preferences")
    if isinstance(prefs, list):                      # the summary call returns the full updated list (it saw the old one)
        seen, clean = set(), []
        for p in prefs:
            p = _line(p)
            if p and p.lower() not in seen:
                seen.add(p.lower())
                clean.append(p)
        prefs = clean[:MAX_PREFS]
    else:
        prefs = list(old.get("preferences") or [])
    note = {"name": name, "suburb": suburb, "address": address, "jobs": jobs[:MAX_JOBS], "preferences": prefs,
            "last_call": when.isoformat(), "calls": int(old.get("calls") or 0) + 1}
    while len(json.dumps(note, ensure_ascii=False)) > MAX_NOTE and (len(note["jobs"]) > 1 or note["preferences"]):
        if len(note["jobs"]) > 1:
            note["jobs"].pop()
        else:
            note["preferences"].pop()
    return note


def worth_keeping(note: dict) -> bool:
    return bool(note.get("name") or note.get("jobs") or note.get("preferences"))


# The extra the post-call summary call is asked for (callrecord.py), so the facts come from the same model call.
FACT_RULES = """Also pull out what the receptionist should remember about this caller for their next call, as "caller":
{"name": first name or "", "suburb": "", "address": street address or "", "job": what this call was about in under 10 words or "",
 "preferences": [short standing preferences or constraints, e.g. "only free after 5pm", "prefers Mandarin", "has a dog", "park in the driveway"]}
Rules for "caller": only facts the caller said themselves on this call or that are in the saved job. Never guess. Never include health,
money, bank or card details, ID numbers, passwords or codes, religion, ethnicity, politics or anything sensitive beyond the job itself;
a language preference is fine. Leave out one-off timing for this job (that's in the job). "preferences" is the FULL updated list:
start from the earlier ones below, drop any the caller contradicted, add new ones; at most 6, each under 10 words. If the caller said
they are not the person remembered below, return {"not_them": true}."""


def fact_prompt(note: dict | None) -> str:
    earlier = (note or {}).get("preferences") or []
    who = (note or {}).get("name") or ""
    return FACT_RULES + f"\nRemembered before: name {who or 'unknown'}; preferences {json.dumps(earlier, ensure_ascii=False)}"


def remember_call(business: dict, record: dict, facts: dict | None, *, forget_requested: bool = False,
                  linked: dict | None = None) -> str:
    """After a call: save the merged note, or delete it if the caller asked. Returns what happened (for the call record)."""
    slug, number = business.get("slug", ""), record.get("caller_number", "")
    if not (enabled() and slug and e164(number)):
        return "off" if not enabled() else "no_number"
    if forget_requested:
        forget(slug, number)
        return "forgotten"
    if not any(t.get("role") == "caller" for t in record.get("transcript") or []):
        return "silent"
    facts = facts if isinstance(facts, dict) else {}
    old = get(slug, number) or ({k: v for k, v in linked.items() if k != "number"} if linked else None)   # linked: the same customer found on another number
    if facts.get("not_them"):
        old, facts = None, {}                        # someone else on the remembered number: start a fresh note from this call's job only
    started = record.get("started_at")
    when = datetime.datetime.fromisoformat(started).astimezone(TZ).date() if started else None
    note = merge(old, job=record.get("job"), facts=facts, when=when)
    if not worth_keeping(note):
        return "nothing"
    put(slug, number, note)
    return "saved"


# ---- using it at call start ----------------------------------------------------------------------------------
def _ago(day: str, today: datetime.date) -> str:
    d = datetime.date.fromisoformat(day)
    n = (today - d).days
    when = d.strftime("%-d %B")
    return f"{when} (today)" if n <= 0 else f"{when} (yesterday)" if n == 1 else f"{when} ({n} days ago)"


def _said(what: str) -> str:
    """A remembered job as it may be said: no bracketed asides ("(same issue)", "(follow-up)") from save_job's wording."""
    return " ".join(re.sub(r"\s*[(\[][^)\]]*[)\]]", "", what or "").split()).strip(" ,.;")


def prompt_block(note: dict | None, business: dict, today: datetime.date | None = None) -> str:
    """The text added to Jessa's instructions for a returning caller ('' for a new one). 2026-11-26: "it should just
    know their name that's it and pick up and see what they want": the greeting is the usual one with their name, and earlier
    jobs are background she uses only once the caller brings them up."""
    if not note or not worth_keeping(note):
        return ""
    today = today or datetime.datetime.now(TZ).date()
    o = business.get("owner", "the owner")
    facts = []
    if note.get("name"):
        facts.append(f"- Name: {note['name']}")
    addr, sub = note.get("address") or "", note.get("suburb") or ""
    if addr and sub and sub.lower() not in addr.lower():
        addr = f"{addr}, {sub}"
    if addr or sub:
        facts.append(f"- Address: {addr or sub}")
    jobs = [j for j in note.get("jobs") or [] if _said(j.get("what"))]
    if jobs:
        facts.append("- Earlier calls: " + "; ".join(
            f"{_ago(j['date'], today)} {_said(j['what'])}" + (f" ({j['suburb']})" if j.get("suburb") else "") for j in jobs))
    if note.get("preferences"):
        facts.append("- Preferences: " + "; ".join(note["preferences"]))
    name = note.get("name") or ""
    import providers
    after = providers.job_save() == "after"      # JOB_SAVE=after: no save_job tool in the call (jobextract.py)
    # only with preferences saved: with none, the example in it was copied as an invented "after five like last time?"
    prefs_rule = ('- Use the preferences quietly: when you get to the callback time, offer the time that suits them ("After 5 like last '
                  'time?") instead of asking openly' + ('' if after else ', and pass the rest on in save_job notes') + '. Never read the list out.\n'
                  if note.get("preferences") else "")
    head = ("This number has called before. Background from earlier calls (it may be out of date), for you only, never read out. "
            "They haven't said why they're calling today: let them tell you, and only talk about an earlier job once they bring it up.")
    import example_bank
    if example_bank.lean():              # the lean prompt: facts only (the opening line above already has their name)
        return f"\n\n# Returning caller\n{head}\n" + "\n".join(facts)
    return f"""

# Returning caller
{head}
{chr(10).join(facts)}
- You already know {"their name" if name else "who they are"}{" and address" if (addr or sub) else ""}: never ask for {"them" if name and (addr or sub) else "it"} again. Before you {"sum up" if after else "call save_job"}, confirm the address in one short question ("Still at ..., yeah?"); if they've moved, take the new one.
- Don't ask about a callback number: they're ringing from the number you have, so use it. Only read back a number if they give you a different one.
- If they say nobody came or nobody called back last time, say sorry properly in one short sentence, tell them you'll flag it for {o} as a follow-up{"" if after else ', and put "follow-up: missed last time" in the save_job notes'}.
{prefs_rule}- If the person says they're not {name or 'the person remembered'}, apologise, treat it as a new caller and don't mention anything above.
- If they ask what you remember, say it in a sentence. If they ask you to forget them or not keep their details, call forget_caller and tell them it's done; {o} can see and delete these notes too."""


def test_caller(job_metadata: str, key: str = "caller_number") -> str:
    """Test runs only (CALLER_MEMORY_TEST=1 on a named test worker): a caller number from the dispatch metadata
    ({"business": ..., "caller_number": "+61..."}), since a test call over WebRTC has no SIP caller id. Real calls use sip.phoneNumber.
    key="dialled_number" stands in for sip.trunkPhoneNumber the same way (to test an unknown dialled number)."""
    if os.environ.get("CALLER_MEMORY_TEST") != "1":
        return ""
    try:
        return str(json.loads(job_metadata or "{}").get(key) or "")
    except (ValueError, AttributeError):
        return ""


def instructions(base: str, note: dict | None, business: dict, today: datetime.date | None = None) -> str:
    """Jessa's full instructions: the business prompt, with the opening line swapped and the returning-caller block added when
    this number is remembered (unchanged otherwise)."""
    block = prompt_block(note, business, today)
    if not block:
        return base
    from prompt import _extras
    old = f'# Opening line\n"{_extras(business)["opening"]}"'
    return base.replace(old, f'# Opening line\n"{greeting(note, business)}"', 1) + block


_HELLO = re.compile(r"^(hi|hiya|hello|hey|g'?day|good (?:morning|afternoon|evening))\b[\s,!.]*", re.I)
_SMALL_FIRST = {"thanks", "thank", "you", "you've", "you're", "welcome", "this", "it's"}


def greeting(note: dict | None, business: dict) -> str:
    """The opening line for a remembered caller: the business's usual greeting (its own Greeting setting if set) with
    "Hi <name>" in front, and nothing about earlier jobs. With no name, the usual greeting as it is.
    'Hi, thanks for calling Hartwell, this is Jessa, how can I help?' -> 'Hi Omar, thanks for calling Hartwell, this is Jessa, how can I help?'"""
    from prompt import _extras
    o = _extras(business)["opening"].strip()
    name = ((note or {}).get("name") or "").strip()
    if not name:
        return o
    rest = _HELLO.sub("", o, count=1).strip()
    if not rest:
        return f"Hi {name}, how can I help?"
    if rest.split(" ", 1)[0].strip(",.!?").lower() in _SMALL_FIRST:
        rest = rest[0].lower() + rest[1:]
    return f"Hi {name}, {rest}"


def tools(state) -> list:
    """The forget_caller tool for a call that has a memorable number (none for withheld numbers or web calls)."""
    if not (enabled() and e164(getattr(state, "caller_number", ""))):
        return []
    from livekit.agents import function_tool

    @function_tool
    async def forget_caller() -> str:
        """Forget this caller: delete what is remembered about them from earlier calls and don't keep anything from this call.
        Only when the caller asks you to forget them or not to keep their details."""
        state.forget_caller = True
        return "Done: nothing about this caller will be kept. Tell them in a few words, then carry on."
    return [forget_caller]
