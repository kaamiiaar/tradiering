"""Sound-alike Victorian suburbs: what speech-to-text heard -> the real suburbs it most likely was, best first.

Why: Deepgram nova-3 heard "Heidelberg" as "Highville Bridge" (saved on the job as the suburb, though
Heidelberg was a keyterm) and "Carlton" as "Carson". A keyterm list holds about 55 suburbs; Victoria has 3,327. So:
- similar(): a phonetic key per suburb (sounds, not spelling: "Highville Bridge" is h-v-l-b-r-j, "Heidelberg" h-d-l-b-r-g),
  compared with a sound-weighted edit distance on the whole phrase with its spaces joined ("Fits Roy" -> Fitzroy), blended with
  plain spelling similarity, nudged towards the business's own and nearby suburbs and well-known ones. All local, about 1 ms.
- hint_for(): during the call, after a caller turn that answers "which suburb?" (or says "in <place>"), a one-line note for the
  brain's next reply when what was heard isn't a real suburb but clearly sounds like one (agent.llm_node, SUBURB_HINT=1).
  A real suburb, a name, a street, "Melbourne", "the city", a place outside Victoria or a non-place answer gives nothing.
- suburbs.fix() uses similar() after the call too, so the saved job gets the right suburb ("suburb heard as X" in notes).
"""
from __future__ import annotations

import math, os, re

import suburbs

ON = lambda: os.environ.get("SUBURB_HINT", "0").strip().lower() in ("1", "on", "true", "yes")

MIN_SCORE = 0.70        # the best match's score for a hint (or a fix); tuned on tests/test_soundalike.py ("Highville Bridge" 0.79)
REGIONAL_MIN = 0.90     # a town outside Greater Melbourne must be a much closer match
UNASKED_EXTRA = 0.08    # "...I'm in <X>" when she didn't just ask for the suburb: a closer match needed
MARGIN = 0.035          # ...and it must beat the next different-sounding suburb by this much, or both are named
LOCAL_BONUS = 0.06      # one of the suburbs the business lists, or the ~40 nearest them
KNOWN_BONUS = 0.03      # a well-known Melbourne suburb (providers.MELBOURNE_SUBURBS)
REGIONAL_PENALTY = 0.12  # a town outside Greater Melbourne: lots of small towns with names close to anything
FAR_KM, FAR_PENALTY = 30, 0.06   # a Greater Melbourne suburb this far from the business (or the CBD) that isn't well known

# ---------------------------------------------------------------- phonetic key


_RULES = [(r"^kn", "n"), (r"^wr", "r"), (r"^gn", "n"), (r"^ps", "s"), (r"mb$", "m"), (r"tch", "c"), (r"dge|dg", "j"),
          (r"^gh", "g"), (r"gh", ""), (r"ph", "f"), (r"ck", "k"), (r"sch", "sk"), (r"wh", "w"), (r"qu", "kw"), (r"q", "k"),
          (r"x", "ks"), (r"sh|ch", "c"), (r"th", "0"), (r"c(?=[eiy])", "s"), (r"c", "k"), (r"g(?=[eiy])", "j"),
          (r"z", "s"), (r"(?<=[aeiou])w", ""), (r"(?<=[aeiou])y", ""), (r"(?<!^)h", ""), (r"(.)\1+", r"\1"),
          (r"y", "i"), (r"([aeiou])[aeiou]+", r"\1")]
_RULES = [(re.compile(a), b) for a, b in _RULES]


def phon(s: str) -> str:
    """A rough sound key, similar spellings merged and a vowel run kept as its first vowel: 'Highville Bridge' -> 'hivilebrij',
    'Heidelberg' -> 'hedelberg'."""
    s = re.sub(r"[^a-z]", "", (s or "").lower())
    for rx, to in _RULES:
        s = rx.sub(to, s)
    return s


def cons(s: str) -> str:
    """The sound key's consonants (the first sound kept even if a vowel): 'Heidelberg' -> 'hdlbrg'."""
    p = phon(s)
    return p[:1] + re.sub(r"[aeiou]", "", p[1:]) if p else ""


# sounds phone audio mixes up (and any two vowels): a cheap swap (0.35); anything else costs 1
_NEAR = [set("aeiou"), set("pb"), set("td0"), set("fv0"), set("kgj"), set("sc"), set("cj"), set("mn"), set("lr"), set("wv"), set("tf"), set("dv")]   # d~v: "Heidelberg" heard "Highville" (2026-11-26)


_CHEAP = {(x, y) for g in _NEAR for x in g for y in g if x != y}


def _sub(a: str, b: str) -> float:
    return 0.0 if a == b else 0.35 if (a, b) in _CHEAP else 1.0


_SOFT = set("lrhwaeiou")     # sounds that drop out or creep in on a phone line ("Carlton" said "Car'ton"): half price


def _gap(ch: str) -> float:
    return 0.5 if ch in _SOFT else 1.0


def _dist(a: str, b: str) -> float:
    """Edit distance with cheap swaps for similar sounds and cheap gaps for soft ones."""
    prev = [0.0]
    for cb in b:
        prev.append(prev[-1] + _gap(cb))
    gb = [_gap(cb) for cb in b]
    for ca in a:
        ga = _gap(ca)
        cur = [prev[0] + ga]
        for j, cb in enumerate(b):
            d = prev[j] if ca == cb else prev[j] + (0.35 if (ca, cb) in _CHEAP else 1.0)
            x, y = prev[j + 1] + ga, cur[j] + gb[j]
            cur.append(d if d <= x and d <= y else x if x <= y else y)
        prev = cur
    return prev[-1]


def _sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return max(0.0, 1 - _dist(a, b) / max(len(a), len(b)))


def _spell(a: str, b: str) -> float:
    """Plain spelling similarity on the letters (spaces dropped)."""
    import difflib
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


# ---------------------------------------------------------------- the suburb pool

_pool: list[tuple] | None = None      # (name, letters, phon, cons, metro, lat, lon)
_index: dict[str, list[int]] | None = None                       # cons bigram -> pool ids


def _bigrams(c: str) -> set[str]:
    c = "^" + c + "$"
    return {c[i:i + 2] for i in range(len(c) - 1)}


def pool():
    global _pool, _index
    if _pool is None:
        out, idx = [], {}
        for k, (name, metro, lat, lon) in suburbs.rows().items():
            if suburbs._NOT_SUBURB.search(name):
                continue
            letters = k.replace(" ", "")
            c = cons(letters)
            if len(c) < 2:
                continue
            for g in _bigrams(c):
                idx.setdefault(g, []).append(len(out))
            out.append((name, letters, phon(letters), c, metro, lat, lon))
        _pool, _index = out, idx
    return _pool


CBD = (-37.8136, 144.9631)
_local_cache: dict[str, tuple[set[str], tuple[float, float]]] = {}


def local(business: dict | None) -> tuple[set[str], tuple[float, float]]:
    """(the suburbs this business lists and the ~40 nearest them, lower case; the middle of the ones it lists, else the CBD)."""
    area = (business or {}).get("area", "") if isinstance((business or {}).get("area"), str) else ""
    if area not in _local_cache:
        import providers
        own = providers._suburbs(area, 20) if area else []
        pts = [suburbs.rows()[suburbs._key(x)] for x in own if suburbs._key(x) in suburbs.rows()]
        mid = (sum(p[2] for p in pts) / len(pts), sum(p[3] for p in pts) / len(pts)) if pts else CBD
        _local_cache[area] = ({s.lower() for s in own + suburbs.near(own, 40)}, mid)
    return _local_cache[area]


def _km(lat: float, lon: float, mid: tuple[float, float]) -> float:
    return 111.0 * math.hypot(lat - mid[0], (lon - mid[1]) * math.cos(math.radians(mid[0])))


_known: set[str] | None = None


def known() -> set[str]:
    global _known
    if _known is None:
        try:
            import providers
            _known = {s.lower() for s in providers.MELBOURNE_SUBURBS}
        except Exception:
            _known = set()
    return _known


def similar(heard: str, business: dict | None = None, n: int = 3) -> list[tuple[str, float]]:
    """The real suburbs `heard` most likely was, with a score (about 0..1), best first."""
    letters = re.sub(r"[^a-z]", "", suburbs._key(heard))
    c = cons(letters)
    if len(c) < 3 or len(letters) < 4:
        return []                                       # "Kew", "Sam": too short to tell anything apart
    p = phon(letters)
    P = pool()
    hits: dict[int, int] = {}
    for g in _bigrams(c):
        for i in _index.get(g, ()):
            hits[i] = hits.get(i, 0) + 1
    need = max(2, len(c) // 2)
    cands = [i for i, h in hits.items() if h >= need and abs(len(P[i][3]) - len(c)) <= max(2, len(c) // 2)]
    if len(cands) > 150:                                # the most shared sound pairs first (keeps it about a millisecond)
        cands = sorted(cands, key=lambda i: -hits[i] / len(P[i][3]))[:150]
    first = sorted(((_sim(c, P[i][3]), i) for i in cands), reverse=True)[:30]
    (loc, mid), kn = local(business), known()
    scored = []
    for cs, i in first:
        name, l2, p2, c2, metro, lat, lon = P[i]
        s = 0.55 * cs + 0.30 * _sim(p, p2) + 0.15 * _spell(letters, l2)
        if c[0] != c2[0] and _sub(c[0], c2[0]) > 0.5:
            s -= 0.08                                   # a different first sound is rarely a mishearing
        low = name.lower()
        if low in loc:
            s += LOCAL_BONUS
        elif low in kn:
            s += KNOWN_BONUS
        elif not metro:
            s -= REGIONAL_PENALTY
        elif _km(lat, lon, mid) > FAR_KM:
            s -= FAR_PENALTY                            # an outer-fringe locality far from the business ("Korobeit")
        scored.append((name, round(s, 3)))
    scored.sort(key=lambda x: -x[1])
    return scored[:n]


# ---------------------------------------------------------------- in the call: what was heard, and the hint

# places that aren't a suburb to check: Melbourne itself, the city, interstate and NZ cities and big NSW/SA border towns
_NOT_A_SUBURB = {
    "melbourne", "the city", "city", "cbd", "the cbd", "town", "victoria", "vic", "australia", "melbourne cbd",
    "sydney", "brisbane", "perth", "adelaide", "hobart", "darwin", "canberra", "gold coast", "sunshine coast", "newcastle",
    "wollongong", "albury", "wodonga", "wagga", "wagga wagga", "mount gambier", "launceston", "devonport", "cairns",
    "townsville", "toowoomba", "geelong", "ballarat", "bendigo", "bondi", "parramatta", "auckland", "nsw", "queensland",
    "tasmania", "new south wales", "south australia", "western australia", "the eastern suburbs", "eastern suburbs",
    "northern suburbs", "western suburbs", "penrith", "ipswich", "logan", "geraldton", "bunbury", "mandurah", "cairns",
    "mackay", "rockhampton", "bundaberg", "dubbo", "orange", "bathurst", "tamworth", "armidale", "lismore", "byron bay",
    "port macquarie", "coffs harbour", "griffith", "broken hill", "mildura", "renmark", "alice springs", "christchurch", "south east", "the south east", "inner city", "the inner city", "the hills",
}
# first names a caller gives (data/first_names.txt): never a suburb hint ("Jordan" ~ Jordanville, "Ashley" ~ Oakleigh)
_NAMES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "first_names.txt")
NAMES = {w for line in open(_NAMES_PATH, encoding="utf-8") if not line.startswith("#") for w in line.split()}

_STREET = re.compile(r"\b(street|st|road|rd|avenue|ave|av|court|ct|crescent|cres|drive|dr|place|pl|lane|ln|way|parade|pde|"
                     r"grove|gr|close|terrace|tce|boulevard|blvd|highway|hwy|circuit|cct|square|sq|esplanade)\b\.?", re.I)
_FILLER = set("""i im i'm it its it's is the job jobs job's we were we're our my me he she they place house home
in at from near around out over up down just um uh ah er erm oh yeah yep yes yup no nah mate sorry like so well okay ok
right that's that this thats um hmm actually suburb called there here um its mines mine is's area live living based
and but or a an of to on for with about probably think reckon um near by close next""".split())
_NON_PLACE = re.compile(r"\b(arvo|morning|afternoon|evening|tonight|tomorrow|today|now|anytime|any time|o'?clock|am|pm|"
                        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekend|week|minutes?|hours?|"
                        r"number|mobile|phone|broken|leak\w*|drip\w*|block\w*|burst|water|tap|toilet|drain|pipe|gas|"
                        r"hot|cold|heater|shower|sink|kitchen|bathroom|laundry|roof|power|light|switch|fault|quote|price|"
                        r"cost|how much|thanks|thank|bye|cheers|hello|hi|hey|sure|sounds|good|great|fine|perfect|"
                        r"sure|not sure|dunno|know|same|last time|before|again|worries|problem|station|shops?|school|work|"
                        r"unit|flat|apartment|townhouse|you|your|me|hear|what|who|why|how|office|garden|garage|carport|"
                        r"upstairs|downstairs|basement|backyard|yard|somewhere|everywhere|nowhere|outside|inside|"
                        r"still|playing|working|going|running|stopped|coming|doing|getting|trying|looking|calling|"
                        r"wondering|happening|wanted|wanting|need|needs|needed|"
                        r"january|february|march|april|may|june|july|august|september|october|november|december|"
                        r"lunch|lunchtime|midday|noon|dinner|later|soon|asap|early|late|quarter|past|half|"
                        r"oh|zero|one|two|three|four|five|six|seven|eight|nine|ten|double|triple)\b", re.I)
ASKED_SUBURB = re.compile(r"\b(suburb|whereabouts|where('s| is| are)\b|which area|what area|located|where abouts)", re.I)
_IN_PLACE = re.compile(r"\b(?:in|from|near|around|out at|over at|up at|based at|live at|living at|actually)\s+"
                       r"(?!(?:the|a|an|my|our|your|his|her|their|this|that|these|those|its|it's|it|there|here|some|one|"
                       r"about|front|between|half|time|case|fact|general)\b)"   # "in the kitchen", "in a bit": not a place
                       r"([A-Za-z][A-Za-z' -]{2,40}?)(?=$|[,.!?;]| and | but | so | near | not |, )", re.I)


def _clean(span: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z']+", span)]
    while words and words[0].lower() in _FILLER:
        words.pop(0)
    while words and words[-1].lower() in _FILLER:
        words.pop()
    return " ".join(words)


def candidates(text: str, asked: bool) -> list[str]:
    """Place-like phrases in a caller turn: after 'in'/'from'/'near', or (when she just asked for the suburb) each clause
    with filler words trimmed. Streets, times and job words are dropped."""
    out: list[str] = []
    spans = [m.group(1) for m in _IN_PLACE.finditer(text or "")]
    if asked:
        spans += re.split(r"[,.!?;]| and | but ", text or "")
    for sp in spans:
        if _STREET.search(sp):
            sp = _STREET.split(sp)[-1]                  # "88 Edwardes Street, Reservoir": only what's after a street word
        sp = re.sub(r"\d+", " ", sp)
        c = _clean(sp)
        if not c or len(c.split()) > 3 or _NON_PLACE.search(c):
            continue
        if c.lower() not in (x.lower() for x in out):
            out.append(c)
    return out


def _is_real(phrase: str) -> bool:
    return bool(suburbs.canonical(phrase))


def check(text: str, asked: bool, business: dict | None = None, caller_name: str = "") -> tuple[str, list[str]]:
    """(what was heard, the likely suburbs) when a caller turn names a place that isn't a real suburb but clearly sounds like
    one; else ("", [])."""
    phrases = candidates(text, asked)
    if not phrases:
        return "", []
    # any real suburb or known non-suburb place in the turn: nothing to check ("Reservoir", "Melbourne, east"); a word inside
    # a heard phrase doesn't count ("Heidelberg" in "Heidelberg Vest", "town" in "Franks Town")
    words = re.findall(r"[A-Za-z']+", (text or "").lower())
    inside = set()
    for ph in phrases:
        w = suburbs._key(ph).split()
        inside |= {" ".join(w[i:j]) for i in range(len(w)) for j in range(i + 1, len(w) + 1) if (i, j) != (0, len(w))}
    for i in range(len(words)):
        for j in range(i + 1, min(len(words), i + 4) + 1):
            g = " ".join(words[i:j])
            if g in inside:
                continue
            if g in _NOT_A_SUBURB or (len(g) > 2 and g not in _FILLER and _is_real(g)):
                return "", []
    for ph in phrases:
        got = likely(ph, business, caller_name, extra=0.0 if asked else UNASKED_EXTRA)
        if got:
            return ph, got
    return "", []


def likely(phrase: str, business: dict | None = None, caller_name: str = "", extra: float = 0.0) -> list[str]:
    """The one or two real suburbs a heard phrase that isn't one clearly sounds like, best first; [] when it is a real
    suburb, a name, a place that isn't a suburb, or nothing stands out."""
    phrase = re.sub(r"'s\b", "", phrase)                 # "Jordan's": Jordan
    k = suburbs._key(phrase)
    name = suburbs._key(caller_name).split(" ")[0] if caller_name else ""
    if not k or suburbs.canonical(phrase) or k in _NOT_A_SUBURB or (name and name in k.split()) \
            or (len(k.split()) == 1 and k in NAMES):
        return []
    m = similar(phrase, business, n=4)
    if not m or m[0][1] < (MIN_SCORE if _metro(m[0][0]) else REGIONAL_MIN) + extra:
        return []
    best = m[0]
    close = [x[0] for x in m[1:] if best[1] - x[1] < MARGIN and not _family(best[0], x[0])]
    if len(close) > 1:
        return []                                       # three or more about as likely: not worth a guess
    fam = [x[0] for x in m[1:] if _family(best[0], x[0]) and x[1] >= MIN_SCORE - 0.1]
    return ([best[0]] + close + fam)[:2]


def _metro(name: str) -> bool:
    r = suburbs.rows().get(suburbs._key(name))
    return bool(r and r[1])


def _family(a: str, b: str) -> bool:
    """'Heidelberg' and 'Heidelberg West': the same suburb name with a direction."""
    a, b = a.lower(), b.lower()
    return a.startswith(b + " ") or b.startswith(a + " ")


def hint_text(heard: str, likely: list[str]) -> str:
    if not heard or not likely:
        return ""
    alts = likely[0] if len(likely) == 1 else f"{likely[0]} or {likely[1]}"
    return (f'(Heard "{heard}": not a Victorian suburb. Most likely {alts}. '
            f'Check with them: "{likely[0]}, is that right?")')


def last_turns(chat_ctx) -> tuple[str, str]:
    """(the caller's last line, Jessa's line before it) from a LiveKit ChatContext; ("", "") when the last item isn't the caller."""
    items = [it for it in getattr(chat_ctx, "items", []) if getattr(it, "type", "message") == "message"
             and getattr(it, "role", "") in ("user", "assistant")]
    if not items or items[-1].role != "user":
        return "", ""
    prev = next((it for it in reversed(items[:-1]) if it.role == "assistant"), None)
    return (items[-1].text_content or ""), ((prev.text_content or "") if prev else "")


def hint_for(chat_ctx, business: dict | None) -> str:
    """The one-line note for this reply, or ''. Only on the turn right after the caller spoke."""
    said, prev = last_turns(chat_ctx)
    if not said:
        return ""
    # "which suburb?" alone: the whole answer is the place. Asked with the name too: only "in <place>" counts
    asked = bool(ASKED_SUBURB.search(prev)) and not re.search(r"\bname\b", prev, re.I)
    heard, likely = check(said, asked, business)
    return hint_text(heard, likely)
