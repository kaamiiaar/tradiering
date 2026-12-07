"""The starter example calls for each trade (2026-11-26: "the examples should be dynamic based on the type of customer
onboarded obviously"; "the initial 3 examples shown in the settings for them! but can also be changed").

One JSON file per trade in starter_examples/ (example_bank.TRADES keys, plus generic.json for an unknown trade). Add a trade
by adding its file. Each file:
    trade, emergencies (the trade's usual emergencies, [] for none), safety (one line of safety advice for them),
    service (the service the "do you do X?" example asks about when the business lists none),
    in_suburb / out_suburb (the suburb that example uses, inside or outside the business's area),
    examples: three {title, kind, turns: [{caller, jessa}]}: kind job (a normal job, details out of order), ask ("do you do
    X?", the price and a time), and emergency (only trades that have them) or correction (the caller fixes an answer).
    Trades with an emergency example also have instead_of_emergency: the correction example used when the business has
    no urgent job types.
In the text: {owner}, {business} and {me} stay as placeholders (filled in for display and for the prompt);
{service}, {suburb} and a {"in": ..., "out": ...} line are filled in once, when the starters are copied to a business.

The setup app copies the three into a business that has none of its own, marked as starters (editable, not deletable);
form_prompt.py falls back to them for a business with no examples file.
"""
from __future__ import annotations

import json, os, re

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "starter_examples")
_cache: dict[str, dict] = {}
_SKIP_SERVICE = re.compile(r"quote|measure|free|call ?out|inspection|general .* work|nothing listed", re.I)


def load(trade: str) -> dict:
    """The starter file for a trade key (example_bank.TRADES), generic for anything else."""
    key = trade if trade and os.path.exists(os.path.join(DIR, f"{trade}.json")) else "generic"
    if key not in _cache:
        with open(os.path.join(DIR, f"{key}.json"), encoding="utf-8") as f:
            _cache[key] = json.load(f)
    return _cache[key]


def for_business(b: dict) -> dict:
    import example_bank
    return load(example_bank.trade_of(b))


def emergencies(b: dict) -> list[str]:
    """What counts as an emergency for this business: the tradie's own urgent list when it has one (even an empty one),
    else its trade's usual ones ([] for trades with none, like flooring)."""
    if isinstance(b.get("urgent"), list):
        return [str(x).strip() for x in b["urgent"] if str(x).strip()]
    return list(for_business(b).get("emergencies") or [])


def safety(b: dict) -> str:
    return for_business(b).get("safety") or "Keep everyone safe and away from the danger; call triple zero if anyone's at risk."


def _service(b: dict, d: dict) -> str:
    """The business's own first real service (lower case unless it's a name, like "Rinnai"), else the trade's default."""
    import services
    for name in services.names(b):
        if not _SKIP_SERVICE.search(name) and len(name) <= 40:
            return name if re.search(r"[A-Z].*[A-Z]", name[1:]) else name[0].lower() + name[1:]
    return d.get("service") or "the job"


def starters(b: dict) -> list[dict]:
    """The three starter examples for this business, ready to copy in: [{title, kind, turns}]. The "do you do X?" one asks
    about one of its own services and, when its area isn't all of Melbourne, uses a suburb outside it; trades with
    emergencies swap theirs for a correction when the business has none."""
    import form_prompt
    d = for_business(b)
    out_area = not form_prompt.covers_all_melbourne(b.get("area", "") if isinstance(b.get("area"), str) else "")
    fill = {"service": _service(b, d), "suburb": d.get("out_suburb" if out_area else "in_suburb") or "Brunswick"}

    def text(v) -> str:
        if isinstance(v, dict):
            v = v.get("out" if out_area else "in", "")
        return re.sub(r"\{(service|suburb)\}", lambda m: fill[m.group(1)], v)

    exs = list(d.get("examples") or [])
    if not emergencies(b) and d.get("instead_of_emergency"):
        exs = [d["instead_of_emergency"] if x.get("kind") == "emergency" else x for x in exs]
    return [{"title": text(x["title"]), "kind": x.get("kind", ""),
             "turns": [{"caller": text(t["caller"]), "jessa": text(t["jessa"])} for t in x["turns"]]} for x in exs]
