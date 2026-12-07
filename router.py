"""Two-model routing for the live receptionist (LLM_ROUTER=on): the fast model answers the simple turns, a smarter one
the hard ones. The idea is ElevenLabs' Interaction Engine (2026-11): cheap model for most of a call, smart model only
where it matters, so we save tokens without losing quality on the turns that count.

  LLM_ROUTER=on                  route per turn (default off: every turn on LLM_MODEL, exactly as before)
  LLM_MODEL_SMART=openai/gpt-4.1 the smart model (default; same family as gpt-4.1-mini, non-reasoning, same tool calls)

`decide()` is a pure function of the conversation so far (no network): it reads the caller's latest words and returns
("smart", reason) or ("fast", reason). The smart model gets:
  price      the caller asks what something costs (answers must match the tradie's price list)
  booking    reschedule, cancel, move or follow up an existing job
  upset      angry or frustrated caller (sticky: the next two caller turns too)
  confused   the caller says they don't understand
  emergency  burst pipe, flooding, gas smell, sparks: safety advice and the transfer must be right (sticky, as upset)
  long       a long turn (40+ words): usually several things at once
Everything else stays fast: greetings, hours, "can I get a quote", taking the name, number and address, read-backs.
Tool follow-ups (the step after save_job, get_current_time, ...) stay fast too: the tool's reply already says what to
say next, and that step is the second LLM round trip of the turn, so a slower model there is heard as a pause.
"""
import re

LONG_TURN_WORDS = 40
STICKY = {"upset": 2, "emergency": 2}   # these last: keep the smart model for this many more caller turns

RULES = [   # (reason, pattern) checked in this order on the caller's latest words, lower-cased
    ("emergency", r"\bburst|flood|water (is )?(going )?everywhere|gas (smell|leak)|smell (of )?gas|sparks?\b|sewage|"
                  r"overflow|no water at all|ceiling.*(leak|drip|collaps)"),
    ("upset", r"not happy|unhappy|ridiculous|disgust|furious|angry|pissed|complain|terrible|useless|rip ?off|sick of|"
              r"fed up|third time|still (broken|not|hasn'?t|leak)|no ?one (has )?(called|rang)|nobody (has )?(called|rang)|"
              r"\bf+u+c+k|\bshit\b|bloody hell|waste of|joke\b|unacceptable"),
    ("confused", r"(don'?t|do not) understand|what do you mean|confus|makes no sense|doesn'?t make sense|i'?m lost"),
    ("booking", r"reschedul|cancel|postpone|push (it|that|the \w+) back|bring (it|that|the \w+) forward|"
                r"(move|change) (it|that|my|the) (booking|appointment|job|time|day)|different (day|time)|"
                r"already (booked|been|came)|(came|come|was) out (last|on|yesterday)|last (week|time) (he|you|dave)"),
    ("price", r"how much|\bcosts?\b|\bprices?\b|\bpricing\b|\bcharge|\bfees?\b|\brates?\b|expensive|cheap|"
              r"\bdollars?\b|\bbucks\b|\$\s?\d|ballpark|rough (idea|figure)"),
]
_COMPILED = [(r, re.compile(p)) for r, p in RULES]


def _caller_turns(chat_ctx) -> list[str]:
    return [(m.text_content or "") for m in chat_ctx.items if getattr(m, "type", "") == "message" and m.role == "user"]


def decide(chat_ctx) -> tuple[str, str]:
    """('smart' | 'fast', reason) for the reply being generated now."""
    items = chat_ctx.items
    if items and getattr(items[-1], "type", "") == "function_call_output":
        return "fast", "tool follow-up"
    turns = _caller_turns(chat_ctx)
    if not turns:
        return "fast", "opening"
    last = turns[-1].lower()
    for reason, rx in _COMPILED:
        if rx.search(last):
            return "smart", reason
    if len(last.split()) >= LONG_TURN_WORDS:
        return "smart", "long"
    for reason, n in STICKY.items():
        rx = dict(_COMPILED)[reason]
        if any(rx.search(t.lower()) for t in turns[-1 - n:-1]):
            return "smart", f"{reason} (earlier)"
    return "fast", "simple"
