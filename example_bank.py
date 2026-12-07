"""The example bank: Jessa's example calls in three layers, and the picker that chooses a few for each reply.

Layers (example_bank/ and businesses/), the later one wins when they disagree:
1. shared.md: calls every trade gets (wrong numbers, sales calls, complaints, after hours, price with no price set...).
2. <trade>.md: TradieRing's official calls for one trade (plumber, electrician, carpenter, ... the app's 10 trades).
3. businesses/<slug>.prefs.md: one tradie's own rules ("always quote the $120 call-out", "never book Fridays"), word for word
   from Teach Jessa, and optionally their own example calls. The rules always go in the prompt as PRIORITY RULES (prefs_block,
   TEACH_RULES) above the examples, win over every example and are never searched; their calls join the pick
   and rank ahead of trade and shared calls when they match about as well.

A library file holds whole conversations in the format the model reads:
    ### ca-01 · Deck quote, size and timber
    Checked: no
    Q: what the caller says
    A: what Jessa says
    → save_job {"name": "Mark", ...}
    ← Saved.
with {placeholders} for the business's names and prices (PLACEHOLDERS). `Checked:` says whether a person has checked it.

Picking: every caller line (Q:) of every conversation is indexed by its words plus the call state it was said in (the
caller's first line or not, a job already saved or not, the last tool). Keyword search (BM25 over light stems) always runs,
well under a millisecond; meaning search (fastembed BAAI/bge-small-en-v1.5) joins it with EXAMPLES_SEMANTIC=on when installed.
A business only ever picks from shared + its own trade + its own calls: a carpenter never gets a plumbing call.

Settings: EXAMPLES=bank turns it on (default "md": the old examples.md, unchanged); EXAMPLES_PICK (8) calls per pick;
EXAMPLES_PER_TURN (on) adds a pick from the caller's words (agent.py llm_node), EXAMPLES_SEMANTIC (off).
EXAMPLES_PICK_AT: "whole" (default since 2026-11-26, "ok give the whole bank then"): every call of the business's library
(its own, its trade's and the shared calls, about 20,000 tokens) in the system prompt once, cached; no picks; only the time and
rules note changes per turn. Text calls 21 each: 159/161 details and 63/63 rules, against 147/161 and 60/63 for "windows".
"windows" (default before that; "our approach was finding best examples and sending"): a fresh pick for
every reply, but small: the EXAMPLES_WINDOWS (4) best-matching caller lines, each with 2 lines before and 4 after from its call, in
the note at the end of the request (after the cached prefix: about 600 uncached tokens instead of 2,000). "first": one pick per call, from the caller's first real line, kept in the same place
for the rest of the call, so it sits in the cached prompt prefix (CallPick); "turn": a fresh pick after the latest line on
every reply (until 2026-11-26: about 2,000 uncached tokens a turn, most of the bill on a fast host).
JESSA_NOW_LINE (on): the day, time and open or after-hours line go in a short note at the end of each reply's request
(now_tail), so there's no get_current_time round trip; the tool and its example lines are left out.
JOB_SAVE=after (default with JESSA_BRAIN=new): no save_job tool either, so its lines and results are left out of every
rendered call (no_save_tool) and the "job saved" call state no longer counts in the pick; the job is read from the
transcript after the call (jobextract.py).
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
from dataclasses import dataclass, field

log = logging.getLogger("receptionist")

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.environ.get("EXAMPLE_BANK_DIR") or os.path.join(HERE, "example_bank")


def _on(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "on", "true", "yes")


def enabled() -> bool:
    """EXAMPLES=bank: pick from the bank. Anything else (default "md"): the old examples.md, exactly as before."""
    return os.environ.get("EXAMPLES", "md").strip().lower() == "bank"


def rules_on() -> bool:
    """TEACH_RULES=on: the tradie's own rules (prefs_block, the PRIORITY RULES) go in the prompt. Default on with JESSA_BRAIN=new
    (2026-11-25: the tradie's words as rules, as is, above the examples, winning even when they clash), off with legacy
    (the live version of 2026-11-24 never had them), whatever EXAMPLES is."""
    default = "on" if os.environ.get("JESSA_BRAIN", "legacy").strip().lower() == "new" else "off"
    return _on("TEACH_RULES", default)


def lean() -> bool:
    """JESSA_PROMPT=lean (with EXAMPLES=bank): prompt.lean_prompt, teaching by example only. Default full (the switch is approved the switch)."""
    return os.environ.get("JESSA_PROMPT", "full").strip().lower() == "lean" and enabled()


def per_turn() -> bool:
    return enabled() and _on("EXAMPLES_PER_TURN", "on")


def pick_at() -> str:
    v = os.environ.get("EXAMPLES_PICK_AT", "whole").strip().lower()
    return v if v in ("windows", "first", "turn", "whole") else "whole"


WINDOWS = int(os.environ.get("EXAMPLES_WINDOWS", "4"))


def now_line_on() -> bool:
    """JESSA_NOW_LINE (on with the example bank): the time and open status in each reply's tail note, no get_current_time tool."""
    return enabled() and _on("JESSA_NOW_LINE", "on")


PICK = int(os.environ.get("EXAMPLES_PICK", "8"))

# The 10 trades the onboarding app offers -> their library file. Same regexes as the app's trade guess,
# tried on the business's trade, then its services, then its name.
TRADES = ["plumber", "electrician", "carpenter", "builder", "painter", "tiler", "flooring", "landscaper", "roofer", "handyman"]
GUESS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"plumb|drain|gas ?fit", re.I), "plumber"),
    (re.compile(r"electric|sparky|spark|wiring|solar", re.I), "electrician"),
    (re.compile(r"carpent|joiner|deck", re.I), "carpenter"),
    (re.compile(r"build|construct|renov", re.I), "builder"),
    (re.compile(r"paint", re.I), "painter"),
    (re.compile(r"til(e|ing)", re.I), "tiler"),
    (re.compile(r"floor|carpet|timber", re.I), "flooring"),
    (re.compile(r"landscap|garden|lawn|turf", re.I), "landscaper"),
    (re.compile(r"roof|gutter", re.I), "roofer"),
    (re.compile(r"handy|odd ?job|maint", re.I), "handyman"),
]


def trade_of(b: dict) -> str:
    """The library trade for a business ("plumbing" -> plumber, "Flooring" -> flooring), or "" for shared calls only."""
    for text in (b.get("trade"), b.get("services"), b.get("name")):
        t = (text or "").strip().lower()
        if not t:
            continue
        if t in TRADES:
            return t
        for rx, key in GUESS:
            if rx.search(t):
                return key
    return ""


# ---------------------------------------------------------------- parsing

TOOLS = {"get_current_time", "save_job", "transfer_to_owner", "end_call", "forget_caller"}   # agent.py + memory.py
SAVE_JOB_ARGS = {"name", "suburb", "problem", "urgency", "callback_number", "callback_time", "address", "notes"}
URGENCY = {"emergency", "urgent", "routine"}
PLACEHOLDERS = {"owner", "business", "me", "suburb", "suburb_2", "suburb_3", "outside_suburb", "callout",
                "caller_id_end", "now", "now_after", "next_open", "callback"}

_LINE = re.compile(r"^(Q|A|Note):\s?(.*)$|^(→|←)\s?(.*)$")
_STOP = {"a", "an", "the", "to", "of", "and", "or", "it", "is", "on", "in", "for", "my", "me", "i", "you", "can", "please",
         "could", "would", "will", "be", "that", "this", "at", "with", "do", "does", "uh", "um", "so", "just", "yeah", "yep",
         "hi", "hello", "g'day", "oh", "um", "ah", "like", "we", "our", "your", "im", "i'm", "it's", "its", "there", "have",
         "got", "get", "was", "are", "um,", "know", "but", "what", "if", "um.", "um?", "hey", "mate"}


@dataclass
class Conversation:
    id: str
    title: str
    section: str
    lines: list[tuple[str, str]]       # (kind, text): kind is Q, A, Note, call or result
    layer: str = "shared"              # shared, trade or business
    checked: str = "no"
    source: str = ""                   # file it came from (for checks and logs)
    lineno: int = 0


@dataclass
class Turn:
    conv: int
    words: list[str]
    first: bool                        # the caller's first line of the call
    saved: bool                        # a job was already saved when this was said
    last_tool: str
    text: str = ""
    tf: dict = field(default_factory=dict, repr=False)
    line: int = 0                      # index of this line in its conversation's lines
    vec: list[float] | None = field(default=None, repr=False)


def parse(text: str, layer: str = "shared", source: str = "") -> list[Conversation]:
    """The conversations in a library file, in order. "## " starts a section, "### id · title" a conversation."""
    convs, section, cur = [], "", None
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("### "):
            cid, _, title = line[4:].partition("·")
            cur = Conversation(cid.strip(), title.strip(), section, [], layer, "no", source, n)
            convs.append(cur)
            continue
        if line.startswith("## ") or line.startswith("# "):
            section, cur = line.lstrip("#").strip(), None
            continue
        if cur is None:
            continue
        if line.lower().startswith("checked:"):
            cur.checked = line.split(":", 1)[1].strip()
            continue
        m = _LINE.match(line)
        if not m:
            continue
        if m.group(1):
            cur.lines.append((m.group(1), m.group(2).strip()))
        else:
            cur.lines.append(("call" if m.group(3) == "→" else "result", m.group(4).strip()))
    return [c for c in convs if c.lines]


def tool_call(text: str) -> tuple[str, dict | None]:
    """'save_job {"name": "Mark"}' -> ("save_job", {...}); the args are None when they aren't valid JSON."""
    name, _, rest = text.partition(" ")
    rest = rest.strip() or "{}"
    try:
        args = json.loads(rest)
    except ValueError:
        return name, None
    return name, args if isinstance(args, dict) else None


def problems(c: Conversation) -> list[str]:
    """What's wrong with a conversation (empty when it's well formed). Used by the tests on every library file."""
    out, where = [], f"{c.source}:{c.lineno} {c.id}"
    if not c.lines or c.lines[0][0] != "Q":
        out.append(f"{where}: must start with a Q: line")
    if c.checked.lower() not in ("no", "yes") and not c.checked.lower().startswith("yes"):
        out.append(f"{where}: Checked: must be no or yes (by whom, when)")
    for kind, text in c.lines:
        if kind == "call":
            args = tool_call(text)[1] or {}
            scan = " ".join(str(x) for x in args.values())
        else:
            scan = text
        for ph in re.findall(r"\{([^{}]*)\}", scan):
            if ph not in PLACEHOLDERS:
                out.append(f"{where}: unknown placeholder {{{ph}}}")
        if kind == "call":
            name, args = tool_call(text)
            if name not in TOOLS:
                out.append(f"{where}: no such tool {name!r}")
            elif args is None:
                out.append(f"{where}: {name} arguments aren't valid JSON")
            elif name == "save_job":
                missing = {"name", "suburb", "problem", "urgency", "callback_number", "callback_time"} - set(args)
                extra = set(args) - SAVE_JOB_ARGS
                if missing:
                    out.append(f"{where}: save_job missing {sorted(missing)}")
                if extra:
                    out.append(f"{where}: save_job has unknown args {sorted(extra)}")
                if args.get("urgency") not in URGENCY:
                    out.append(f"{where}: save_job urgency {args.get('urgency')!r}")
            elif name == "transfer_to_owner" and "reason" not in args:
                out.append(f"{where}: transfer_to_owner needs a reason")
        if kind in ("Q", "A") and not text:
            out.append(f"{where}: empty {kind}: line")
    if sum(1 for k, t in c.lines if k == "call" and t.startswith("save_job")) > 1:
        out.append(f"{where}: save_job called more than once")
    return out


# ---------------------------------------------------------------- the business layer (prefs files)

def prefs_path(slug: str, businesses_dir: str | None = None) -> str:
    import businesses
    return os.path.join(businesses_dir or businesses.DIR, f"{os.path.basename(slug)}.prefs.md")


PREFS_TEMPLATE = "# Preferences\n\n## Examples\n"


def parse_prefs(text: str) -> tuple[list[str], str]:
    """A prefs file -> (its rule lines, the text of its example calls). Rules are the "- " lines before "## Examples"."""
    head, _, examples = text.partition("\n## Examples")
    rules = [ln.strip()[2:].strip() for ln in head.splitlines() if ln.strip().startswith("- ") and ln.strip()[2:].strip()]
    return rules, ("## Examples" + examples) if examples else ""


def load_prefs(slug: str, businesses_dir: str | None = None) -> tuple[list[str], list[Conversation]]:
    """The business's rules and its own example calls; ([], []) when it has no prefs file."""
    p = prefs_path(slug, businesses_dir)
    try:
        text = _readfile(p)
    except OSError:
        return [], []
    rules, ex = parse_prefs(text)
    return rules, parse(ex, "business", os.path.basename(p)) if ex else []


def _clean_line(s: str, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:limit]


def append_pref(slug: str, rule: str, businesses_dir: str | None = None) -> str:
    """Add one rule line to a business's prefs file (made if missing), e.g. for the app's Teach button. Returns the line."""
    rule = _clean_line(rule, 200).lstrip("-# ").strip()
    if not rule:
        raise ValueError("empty preference")
    p = prefs_path(slug, businesses_dir)
    text = _readfile(p) if os.path.exists(p) else PREFS_TEMPLATE
    head, sep, rest = text.partition("\n## Examples")
    head = head.rstrip("\n") + f"\n- {rule}\n"
    _write(p, head + (sep + rest if sep else "\n## Examples\n"))
    return rule


def append_example(slug: str, title: str, turns: list[tuple[str, str]], businesses_dir: str | None = None) -> str:
    """Add one example call to a business's prefs file. turns: [("Q", "..."), ("A", "..."), ("call", 'save_job {...}'),
    ("result", "Saved.")]. Returns its id (own-01, own-02...). The new call is unchecked until the tradie or we check it."""
    title = _clean_line(title, 80).replace("·", "-") or "Example"
    prefix = {"Q": "Q: ", "A": "A: ", "Note": "Note: ", "call": "→ ", "result": "← "}
    body = [prefix[k] + _clean_line(t, 500) for k, t in turns if k in prefix and _clean_line(t, 500)]
    if not body or not body[0].startswith("Q: "):
        raise ValueError("an example starts with what the caller says (Q:)")
    p = prefs_path(slug, businesses_dir)
    text = _readfile(p) if os.path.exists(p) else PREFS_TEMPLATE
    if "\n## Examples" not in "\n" + text:
        text = text.rstrip("\n") + "\n\n## Examples\n"
    n = 1 + max([int(x) for x in re.findall(r"^### own-(\d+)", text, re.M)] or [0])
    cid = f"own-{n:02d}"
    _write(p, text.rstrip("\n") + f"\n\n### {cid} · {title}\nChecked: no\n" + "\n".join(body) + "\n")
    return cid


def _readfile(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ---------------------------------------------------------------- the index and the pick

def _stem(w: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def words(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in _STOP]


def _turns(convs: list[Conversation]) -> list[Turn]:
    out = []
    for ci, c in enumerate(convs):
        first, saved, last_tool = True, False, ""
        for j, (kind, text) in enumerate(c.lines):
            if kind in ("Q", "Note"):
                ws = words(text)
                tf: dict[str, int] = {}
                for w in ws:
                    tf[w] = tf.get(w, 0) + 1
                out.append(Turn(ci, ws, first, saved, last_tool, text, tf, line=j))
                first = False
            elif kind == "call":
                last_tool = text.split(" ", 1)[0]
                if last_tool == "save_job":
                    saved = True
    return out


LAYER_BONUS = {"shared": 0.0, "trade": 0.4, "business": 1.5}   # a close match from a later layer ranks ahead


class Library:
    def __init__(self, convs: list[Conversation], semantic: bool | None = None):
        self.convs = convs
        self.turns = _turns(convs)
        n = len(self.turns) or 1
        self.avg = sum(len(t.words) for t in self.turns) / n or 1.0
        df: dict[str, int] = {}
        self.post: dict[str, list[int]] = {}
        for i, t in enumerate(self.turns):
            for w in t.tf:
                df[w] = df.get(w, 0) + 1
                self.post.setdefault(w, []).append(i)
        self.idf = {w: math.log(1 + (n - d + 0.5) / (d + 0.5)) for w, d in df.items()}
        self.model = None
        if _on("EXAMPLES_SEMANTIC", "off") if semantic is None else semantic:
            self._load_model()

    def _load_model(self):
        try:
            from fastembed import TextEmbedding     # optional: meaning search
            self.model = TextEmbedding("BAAI/bge-small-en-v1.5")
            for t, v in zip(self.turns, self.model.embed([t.text for t in self.turns])):
                t.vec = [float(x) for x in v]
        except Exception as e:                     # missing package or model: keywords only
            log.warning("example bank: meaning search off (%s)", type(e).__name__)
            self.model = None

    def pick(self, said: str, first: bool = False, saved: bool = False, last_tool: str = "", k: int = PICK) -> list[Conversation]:
        """The k conversations whose caller lines best match what was said and the state it was said in."""
        return [self.convs[self.turns[i].conv] for i in self._best(said, first, saved, last_tool, k)]

    def windows(self, said: str, first: bool = False, saved: bool = False, last_tool: str = "", k: int = 4,
                before: int = 2, after: int = 4) -> list[tuple[Conversation, list[tuple[str, str]]]]:
        """The k best-matching caller lines, each with a few lines of its call around it (before, after): the matched
        line, the reply to it and what follows, instead of whole calls. One window per conversation."""
        out = []
        for i in self._best(said, first, saved, last_tool, k):
            t = self.turns[i]
            c = self.convs[t.conv]
            out.append((c, c.lines[max(0, t.line - before): t.line + after + 1]))
        return out

    def _best(self, said: str, first: bool, saved: bool, last_tool: str, k: int) -> list[int]:
        """Indexes of the best-scoring turns, at most one per conversation."""
        q = set(words(said))
        no_save = no_save_tool_on()
        scores = [0.0] * len(self.turns)
        for w in q:                                  # BM25, touching only the turns that have the word
            idf = self.idf.get(w)
            if not idf:
                continue
            for i in self.post.get(w, ()):
                t = self.turns[i]
                f = t.tf[w]
                scores[i] += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * (len(t.words) or 1) / self.avg))
        for i, t in enumerate(self.turns):           # the state counts as much as a decent word match
            s = 1.5 if t.first == first else -0.5
            if not no_save:                          # JOB_SAVE=after: a live call is never "saved", so the flag means nothing
                s += 1.0 if t.saved == saved else -1.0
            if last_tool and t.last_tool == last_tool:
                s += 0.5
            scores[i] += s + LAYER_BONUS.get(self.convs[t.conv].layer, 0.0)
        if self.model is not None and said.strip():
            qv = [float(x) for x in next(iter(self.model.embed([said])))]
            sims = [sum(a * b for a, b in zip(qv, t.vec or [])) for t in self.turns]
            for rank, i in enumerate(sorted(range(len(sims)), key=lambda i: -sims[i])[:50]):
                scores[i] += 3.0 / (1 + rank)
        order = sorted(range(len(scores)), key=lambda i: -scores[i])
        picked, seen = [], set()
        for i in order:
            c = self.turns[i].conv
            if c not in seen:
                seen.add(c)
                picked.append(i)
                if len(picked) >= k:
                    break
        return picked

    def starters(self, k: int = PICK) -> list[Conversation]:
        """The call-start pick, before the caller has said anything: the first call of each trade section, then of each
        shared section, the business's own calls first."""
        if pick_at() == "whole":                            # test: the whole library for this business, once, cached
            return [c for layer in ("business", "trade", "shared") for c in self.convs if c.layer == layer]
        out, seen_sec = [], set()
        for layer in ("business", "trade", "shared"):
            for c in self.convs:
                if c.layer == layer and (layer == "business" or (layer, c.section) not in seen_sec):
                    seen_sec.add((layer, c.section))
                    out.append(c)
        return out[:k]


def _read(name: str) -> list[Conversation]:
    p = os.path.join(DIR, f"{name}.md")
    try:
        return parse(_readfile(p), "shared" if name == "shared" else "trade", f"{name}.md")
    except OSError:
        return []


def files() -> list[str]:
    return ["shared"] + TRADES


_cache: dict[tuple, Library] = {}


def library_for(b: dict) -> Library:
    """Shared + this business's trade + its own calls, built once per business (rebuilt when its prefs file changes)."""
    trade, slug = trade_of(b), b.get("slug", "")
    p = prefs_path(slug) if slug else ""
    mtime = os.stat(p).st_mtime_ns if p and os.path.exists(p) else 0
    key = (DIR, trade, slug, mtime)
    if key not in _cache:
        own = load_prefs(slug)[1] if slug else []
        _cache[key] = Library(own + (_read(trade) if trade else []) + _read("shared"))
    return _cache[key]


# ---------------------------------------------------------------- filling in and rendering

DEFAULT_SUBURBS = ["Preston", "Reservoir", "Coburg"]


def values(b: dict, caller_id: str = "") -> dict:
    """{placeholder: value} for this business."""
    owner = b.get("owner") or "the owner"
    area = [s.strip() for s in re.split(r",| and ", b.get("area") or "") if s.strip()]
    subs = [s for s in area if len(s.split()) <= 3 and not re.search(r"suburb|melbourne|local|area|north|south|east|west(?!\w)", s, re.I)]
    subs = subs + [s for s in DEFAULT_SUBURBS if s not in subs]
    callout = (b.get("prices") or {}).get("callout") or ""
    if "$" not in callout:
        callout = f"{owner} prices that on the call back."
    outside = (b.get("outside_area") or ["Geelong"])[0]
    import callguard
    end = callguard.spoken(callguard.last3(caller_id)) if caller_id else "six seven eight"
    return {"owner": owner, "business": b.get("name") or "the business",
            "me": b.get("receptionist_name", "Jessa") or "the office", "suburb": subs[0], "suburb_2": subs[1],
            "suburb_3": subs[2], "outside_suburb": outside, "callout": callout, "caller_id_end": end,
            "now": "Tuesday 17 November, 2:10 pm", "now_after": "Tuesday 17 November, 8:40 pm", "next_open": "tomorrow at 7 am", "callback": "first thing tomorrow",
            "_ask_number": lean() and not caller_id, "_no_time_tool": now_line_on(),
            "_no_save_tool": no_save_tool_on()}


def fill(text: str, v: dict) -> str:
    return re.sub(r"\{([a-z_0-9]+)\}", lambda m: str(v.get(m.group(1), m.group(0))), text)


_PREFIX = {"Q": "Q: ", "A": "A: ", "Note": "Note: ", "call": "→ ", "result": "← "}


# When the caller's number doesn't show (withheld, web and test calls), the lean prompt has no instruction about it, so the examples
# show it instead: most bank calls were written with caller ID ("Is the number you're calling from best?", "on the number ending
# six seven eight", callback_number "caller ID"). ask_number() turns those into the ask-and-read-back version, with one sample number.
SAMPLE_SPOKEN, SAMPLE_DIGITS = "oh four one two, three four five, six seven eight", "0412345678"
_FROM_Q = re.compile(r"(?:And )?[Ii]s (?:the number you're calling from|this number) (?:best|good|the best one)(?:, yours)?(?: for [^?,]+)?"
                     r"(?:, (\w+))?(?:,? and (?:when suits|when's good))?\?")
_OTHER = re.compile(r"^(?:no|nah|actually no|actually)[,.]?\s*(?:(?:this|it'?s) (?:is )?(?:the|my) [\w' ]+?(?:phone|line)[,.]\s*)?", re.I)
_AFFIRM = re.compile(r"^(?:yes|yep|yeah|yes dear|yes, yes)\b[,.]?\s*(?:(?:this|it'?s|that'?s) (?:one|my \w+|number|is \w+ \w+|fine)[,.]?\s*)?", re.I)
_THIS_NUMBER = re.compile(r"(?:,? and)?,? (?:call (?:me )?(?:any time )?on )?this number(?:'s| is)? ?(?:fine|okay)?", re.I)


def ask_number(lines: list[tuple[str, str]]) -> list[tuple[str, str]]:
    out, i = [], 0
    while i < len(lines):
        k, t = lines[i]
        if k == "A" and _FROM_Q.search(t) and i + 1 < len(lines) and lines[i + 1][0] == "Q" and _AFFIRM.match(lines[i + 1][1]):
            name = _FROM_Q.search(t).group(1)
            q = "What's the best number for {owner} to call you on" + (f", {name}" if name else "") + "?"
            out.append(("A", _FROM_Q.sub(lambda m: q, t, count=1)))
            rest = _AFFIRM.sub("", lines[i + 1][1], count=1).strip()
            out += [("Q", SAMPLE_SPOKEN[0].upper() + SAMPLE_SPOKEN[1:] + "."), ("A", f"So that's {SAMPLE_SPOKEN}?"),
                    ("Q", "Yep" + (f", {rest[0].lower() + rest[1:]}" if rest else "."))]
            i += 2
            continue
        if k == "A" and _FROM_Q.search(t) and i + 1 < len(lines) and lines[i + 1][0] == "Q" and _OTHER.match(lines[i + 1][1]):
            name = _FROM_Q.search(t).group(1)
            q = "What's the best number for {owner} to call you on" + (f", {name}" if name else "") + "?"
            out.append(("A", _FROM_Q.sub(lambda m: q, t, count=1)))
            rest = _OTHER.sub("", lines[i + 1][1], count=1).strip()
            out.append(("Q", rest[0].upper() + rest[1:] if rest else lines[i + 1][1]))
            i += 2
            continue
        if k == "Q" and _THIS_NUMBER.search(t):
            t = _THIS_NUMBER.sub(f", my number's {SAMPLE_SPOKEN},", t, count=1).replace(",,", ",").replace(", ,", ",")
        elif k in ("A", "Q"):
            t = t.replace("the number ending {caller_id_end}", SAMPLE_SPOKEN)
        elif k == "call":
            t = t.replace('"callback_number": "caller ID"', f'"callback_number": "{SAMPLE_DIGITS}"')
        elif k == "result":
            t = re.sub(r"^Saved, with the number they're calling from\.", "Saved.", t)
        out.append((k, t))
        i += 1
    return out


_ONE_SEC = re.compile(r"(?:^|,\s*)one sec\.?$", re.I)


def no_time_tool(lines: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The call's lines without the get_current_time call and its result (JESSA_NOW_LINE: the time is already in the note), and
    without the "One sec." said before it: "A: Thanks Sanjay, one sec." + "A: {owner}'s finished..." -> one A line."""
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(lines):
        k, t = lines[i]
        if k == "call" and t.split(" ", 1)[0] == "get_current_time":
            i += 2 if i + 1 < len(lines) and lines[i + 1][0] == "result" else 1
            if out and out[-1][0] == "A" and _ONE_SEC.search(out[-1][1]):
                rest = _ONE_SEC.sub("", out[-1][1]).strip(" ,")
                if rest:
                    out[-1] = ("A", rest + ".")
                else:
                    out.pop()
            continue
        if k == "A" and out and out[-1][0] == "A" and i and lines[i - 1][0] == "result":
            out[-1] = ("A", out[-1][1] + " " + t)       # the two A lines either side of the dropped call
        else:
            out.append((k, t))
        i += 1
    return out


def no_save_tool_on() -> bool:
    """JOB_SAVE=after (providers.job_save; the default with JESSA_BRAIN=new): no save_job tool in the call, so its example lines go."""
    import providers
    return providers.job_save() == "after"


NOTHING_ELSE = ("No, that's all, thanks.", "Nope, that's it.", "No, all good, thanks.", "That's everything, thanks.",
                "No, that's it, cheers.", "Nah, that's all.")
ANYTHING_ELSE = "Anything else I can help you with?"


def _summary(t: str, name: str) -> str:
    """'Leak in Preston, Dave will call after 3.' -> 'Thanks Sam, leak in Preston, Dave will call after 3. Anything else I
    can help you with?' (2026-11-26: the summary starts with thanks and their name, then asks if there's anything else)."""
    t = t.strip()
    if name and not t.lower().startswith("thanks"):
        first = t.split(" ", 1)[0]
        keep = first.isupper() or first.startswith("{") or first in ("I", "I'll", "I've")
        t = f"Thanks {name}, " + (t if keep else t[:1].lower() + t[1:])
    if not t.endswith("?"):
        t += " " + ANYTHING_ELSE
    return t


def _bye(t: str) -> str:
    """'Thanks Sam, bye.' -> 'No worries Sam, bye.': the summary already said thanks."""
    return re.sub(r"^Thanks\b", "No worries", t.strip())


BYE = re.compile(r"\b(?:bye|goodbye|take care|have a good \w+|talk soon)\b", re.I)
SUMMARY = re.compile(r"\{owner\} (?:will|'ll|can) (?:call|ring|give you a call|be in touch)|\bwill call you\b", re.I)


def no_save_tool(lines: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The call's lines without save_job and its result (JOB_SAVE=after: the job is read from the transcript after the call),
    and the ending was asked for (2026-11-26: "the end it should ask anything else I can help you with", "the summary
    statement should start with thanks {name}"): "Thanks Sam, <summary>. Anything else I can help you with?", the caller
    says no, then "No worries Sam, bye." Before, the dropped save glued summary and bye into one breath, with no chance
    for the caller to answer. A window that starts on a save result loses it too."""
    out: list[tuple[str, str]] = []
    dropped, name, at = False, "", None
    for k, t in lines:
        if k == "call" and t.split(" ", 1)[0] == "save_job":
            dropped = True
            m = re.search(r'"name":\s*"([^"]*)"', t)
            name = m.group(1) if m else name
            if out and out[-1][0] == "A":
                at = len(out) - 1          # the reply that went with save_job is the summary
            continue
        if k == "result" and (dropped or re.match(r"(Not )?[Ss]aved\b", t)):
            dropped = True
            continue
        out.append((k, t))
        dropped = False
    return ending(out, name, at)


def ending(lines: list[tuple[str, str]], name: str = "", at: int | None = None) -> list[tuple[str, str]]:
    """The last summary line ("... {owner} will call you ...") followed by a goodbye: thanks and their name first, "Anything
    else I can help you with?" after it, the caller's next line a "no, that's all", and the bye without a second thanks."""
    idx = [i for i, (k, t) in enumerate(lines) if k == "A" and SUMMARY.search(t)]
    if at is not None:
        idx.append(at)
    if not idx:
        return lines
    i = max(idx)
    bye = next((j for j in range(i + 1, len(lines)) if lines[j][0] == "A"), None)
    if bye is None or not (BYE.search(lines[bye][1]) or bye == i + 1) or any(k == "Q" and "?" in t for k, t in lines[i + 1:bye]):
        return lines            # the call goes on after the summary (a question, a correction): leave it as written
    if not name:
        m = re.search(r"(?:Thanks|thanks|bye|Bye|worries),? ([A-Z][a-z]+)", lines[bye][1])
        name = m.group(1) if m else ""
    out = list(lines[:i]) + [("A", _summary(lines[i][1], name))]
    out.append(("Q", NOTHING_ELSE[sum(map(ord, lines[i][1])) % len(NOTHING_ELSE)]))
    out.append(("A", _bye(lines[bye][1])))
    return out + list(lines[bye + 1:])


def _drops(v: dict):
    """The line filters for this call's settings (values(): _no_time_tool, _no_save_tool), as one function."""
    def run(ls):
        if v.get("_no_time_tool"):
            ls = no_time_tool(ls)
        if v.get("_no_save_tool"):
            ls = no_save_tool(ls)
        return ls
    return run


def render(convs: list[Conversation], v: dict) -> str:
    fix = ask_number if v.get("_ask_number") else (lambda ls: ls)
    drop = _drops(v)
    return "\n\n".join("\n".join(fill(_PREFIX[k] + t, v) for k, t in fix(drop(list(c.lines)))) for c in convs)


# The heading the tradie's rules go under (2026-11-25, his pick; "we will later test multiple variations", so swap it here).
# {owner} is the business's owner name, or "the owner".
PRIORITY_HEADING = "PRIORITY RULES FROM {owner}. Always follow these, even when an example or anything else here clashes with them."

HEADER = ("Example calls. Q: is the caller, A: is you, → is a tool call you make in that same reply and ← its result. Each one "
          "starts after your opening line. Follow their flow, length and tool calls; names, suburbs and numbers in them are "
          "examples, so use the real ones from this call. {rules}The tradie's own examples come before TradieRing's trade "
          "examples, and trade examples before the general ones.")
RULES_WIN = ("The PRIORITY RULES FROM {owner} above always win: where an example clashes with one of them, follow the rule, "
             "not the example. ")
TURN_HEADER = ("Example calls like this one, for your next reply (Q: caller, A: you, → a tool call; names and numbers are "
               "examples).{rules}")
TURN_RULES_WIN = (" The PRIORITY RULES FROM {owner} in your instructions win over every example here: where one clashes with a "
                  "rule, follow the rule.")


def owner_of(b: dict) -> str:
    return str(b.get("owner") or "").strip() or "the owner"


def tradie_rules(b: dict) -> list[str]:
    """The tradie's rules in the prompt for this call: their "- " lines, exactly as saved; [] when TEACH_RULES is off, for an
    unmatched number, or when there are none."""
    if b.get("unmatched") or not b.get("slug") or not rules_on():
        return []
    return load_prefs(b["slug"])[0]


def _header(b: dict, turn: bool = False) -> str:
    """The examples' header; the line saying the tradie's rules win only while this call has rules in the prompt."""
    on = bool(tradie_rules(b))
    if turn:
        return TURN_HEADER.format(rules=TURN_RULES_WIN.format(owner=owner_of(b)) if on else "")
    return HEADER.format(rules=RULES_WIN.format(owner=owner_of(b)) if on else "")


def prefs_block(b: dict) -> str:
    """The tradie's own rules as a prompt section ("" when there are none), word for word under PRIORITY_HEADING. Always in the
    prompt at call start (above the examples), never searched or picked."""
    rules = tradie_rules(b)
    if not rules:
        return ""
    lines = "\n".join(f"- {r}" for r in rules)
    return f"\n# {PRIORITY_HEADING.format(owner=owner_of(b))}\n{lines}\n"


def rules_place() -> str:
    """Where the PRIORITY RULES sit in the call-start prompt: "facts" (default: after the business facts, before the general
    rules and the examples) or "examples" (right above the examples, at the end). For placement tests (text_calls.py)."""
    return os.environ.get("RULES_PLACE", "facts").strip().lower()


def rules_per_turn() -> bool:
    """RULES_PER_TURN (on by default): the per-turn pick repeats the PRIORITY RULES themselves, not only that they win, so they
    sit next to the examples the model reads last. Text calls, 2026-11-25, burst_pipe x10: "Always ask if they have photos"
    followed 8/10 with the rules only at call start, 7/10 with them moved right above the examples, 10/10 repeated per turn."""
    return _on("RULES_PER_TURN", "on")


def prompt_examples(b: dict, caller_id: str = "") -> str:
    """The examples section for the start of a call (before the caller has spoken)."""
    lib = library_for(b)
    return "# Example calls\n" + _header(b) + "\n\n" + render(lib.starters(), values(b, caller_id)) + "\n"


def turn_examples(b: dict, said: str, first: bool, saved: bool, last_tool: str = "", caller_id: str = "",
                  k: int = PICK) -> str:
    lib = library_for(b)
    head = _header(b, turn=True)
    if rules_per_turn() and tradie_rules(b):
        head += "\n\n" + prefs_block(b).strip()
    return head + "\n\n" + render(lib.pick(said, first, saved, last_tool, k), values(b, caller_id))


def call_state(chat_ctx) -> tuple[str, bool, bool, str]:
    """(the caller's latest words, is it their first line, was a job already saved, the last tool called) from a LiveKit
    chat context. Kept loose (getattr) so a LiveKit upgrade can't break a call: worst case, an empty pick."""
    said, users, saved, last_tool = "", 0, False, ""
    for it in getattr(chat_ctx, "items", []) or []:
        typ = getattr(it, "type", "")
        if typ == "message" and getattr(it, "role", "") == "user":
            users += 1
            said = getattr(it, "text_content", "") or ""
        elif typ == "function_call":
            last_tool = getattr(it, "name", "") or ""
            saved = saved or last_tool == "save_job"
    return said, users <= 1, saved, last_tool


def with_turn_examples(chat_ctx, b: dict, caller_id: str = ""):
    """A copy of chat_ctx with this reply's picked examples added at the end as a system message (the prefix, and so the
    prompt cache, is unchanged). Returns chat_ctx itself when there's nothing to add or anything goes wrong."""
    try:
        said, first, saved, last_tool = call_state(chat_ctx)
        if not said.strip():
            return chat_ctx
        text = turn_examples(b, said, first, saved, last_tool, caller_id)
        ctx = chat_ctx.copy()
        ctx.add_message(role="system", content=text)
        return ctx
    except Exception as e:      # never lose a turn over examples
        log.warning("example bank: per-turn pick skipped (%s)", e)
        return chat_ctx


# ---------------------------------------------------------------- one pick per call, and the per-reply tail (2026-11-26)

CALL_HEADER = ("More example calls like this one (Q: caller, A: you, → a tool call you make in that same reply, ← its result; "
               "names, suburbs and numbers are examples, so use the real ones from this call).{rules}")
WINDOWS_HEADER = ("Parts of example calls like this one, for your next reply (Q: caller, A: you, → a tool call you make in that "
                  "same reply, ← its result; each part starts partway through a call; names, suburbs and numbers are examples, so "
                  "use the real ones from this call).{rules}")
MIN_PICK_WORDS = 3     # a first line like "Hi, is this the plumber?" is too thin to pick on: wait for the next one


def now_tail(now_line: str, b: dict) -> str:
    """The short note at the end of each reply's request, the only part that changes every turn: the time and open status
    (JESSA_NOW_LINE) and the tradie's PRIORITY RULES repeated (RULES_PER_TURN; they sit next to what the model reads last)."""
    parts = []
    if now_line:
        parts.append("# Right now\n" + now_line)
    if rules_per_turn() and tradie_rules(b):
        parts.append(prefs_block(b).strip())
    return "\n\n".join(parts)


class CallPick:
    """The example pick for one call. EXAMPLES_PICK_AT=windows (default): small windows picked fresh for each reply, in the note
    at the end. EXAMPLES_PICK_AT=first: made once, from the caller's first line with some words in it
    (or their second line, whatever it says), and put back right after that line on every later reply, so the request
    stays the same from the start up to the newest lines and the host's prompt cache covers it. Only the tail note
    (now_tail) changes per turn. EXAMPLES_PICK_AT=turn keeps the old fresh pick per reply."""

    def __init__(self, b: dict, caller_id: str = ""):
        self.b, self.caller_id = b, caller_id
        self.anchor: str | None = None     # id of the caller's line the pick follows
        self.text = ""

    def _pick(self, chat_ctx) -> None:
        users = [it for it in getattr(chat_ctx, "items", []) or []
                 if getattr(it, "type", "") == "message" and getattr(it, "role", "") == "user"]
        if not users:
            return
        last = users[-1]
        said = getattr(last, "text_content", "") or ""
        if len(words(said)) < MIN_PICK_WORDS and len(users) < 2:
            return
        _, _, saved, last_tool = call_state(chat_ctx)
        head = CALL_HEADER.format(rules=TURN_RULES_WIN.format(owner=owner_of(self.b)) if tradie_rules(self.b) else "")
        lib = library_for(self.b)
        self.text = head + "\n\n" + render(lib.pick(said, len(users) == 1, saved, last_tool), values(self.b, self.caller_id))
        self.anchor = getattr(last, "id", None) or ""

    def windows_text(self, chat_ctx) -> str:
        said, first, saved, last_tool = call_state(chat_ctx)
        if not said.strip():
            return ""
        v = values(self.b, self.caller_id)
        fix = ask_number if v.get("_ask_number") else (lambda ls: ls)
        drop = _drops(v)
        parts = []
        for c, lines in library_for(self.b).windows(said, first, saved, last_tool, WINDOWS):
            lines = drop(fix(list(lines)))
            if lines:
                parts.append("\n".join(fill(_PREFIX[k] + t, v) for k, t in lines))
        head = WINDOWS_HEADER.format(rules=TURN_RULES_WIN.format(owner=owner_of(self.b)) if tradie_rules(self.b) else "")
        return head + "\n\n" + "\n\n".join(parts) if parts else ""

    def context(self, chat_ctx, now_line: str = ""):
        """A copy of chat_ctx with this call's pick after its anchor line and the tail note at the end; chat_ctx itself when
        there's nothing to add or anything goes wrong (never lose a turn over examples)."""
        try:
            if pick_at() == "whole":
                ctx, tail = chat_ctx, now_tail(now_line, self.b)
            elif pick_at() == "windows":
                tail = "\n\n".join(x for x in (self.windows_text(chat_ctx), now_tail(now_line, self.b)) if x)
                ctx = chat_ctx
            elif pick_at() == "turn":
                ctx = with_turn_examples(chat_ctx, self.b, self.caller_id)
                tail = "# Right now\n" + now_line if now_line else ""
            else:
                if self.anchor is None:
                    self._pick(chat_ctx)
                ctx, tail = chat_ctx, now_tail(now_line, self.b)
                if self.text:
                    ctx = chat_ctx.copy()
                    at = next((i + 1 for i, it in enumerate(ctx.items) if getattr(it, "id", None) == self.anchor), None)
                    if at is None:        # the anchor line is gone (history cut): after the caller's first line
                        at = next((i + 1 for i, it in enumerate(ctx.items)
                                   if getattr(it, "type", "") == "message" and getattr(it, "role", "") == "user"), len(ctx.items))
                    ctx.items.insert(at, _system(self.text))
            if tail:
                ctx = ctx.copy() if ctx is chat_ctx else ctx
                ctx.items.append(_system(tail))
            return ctx
        except Exception as e:
            log.warning("example bank: pick skipped (%s)", e)
            return chat_ctx


def _system(text: str):
    from livekit.agents import llm
    return llm.ChatMessage(role="system", content=[text])


def with_tail(chat_ctx, text: str):
    """A copy of chat_ctx with a note at the end (a system message), e.g. the time for an unmatched number."""
    if not text:
        return chat_ctx
    ctx = chat_ctx.copy()
    ctx.items.append(_system(text))
    return ctx
