"""Tell the tradie about a call, and text back callers who hung up early.

Every message is written to calls/outbox/<room>.txt. Texts go out through the sender registered with set_sms_sender() when
SEND_SMS=1; with no sender registered they are only logged. Plug in your carrier's SMS API there (Twilio, Telnyx, MessageMedia...).

A texting number may be shared by several businesses, so every text names the business ("Dave from Ridgeline Plumbing", or
the "- <business>" last line of the call summary); with_business() adds it when a tradie's own template leaves it out.
"""
import os
from typing import Callable
import businesses, callguard, callwords, logging

log = logging.getLogger("receptionist")

OUTBOX = os.path.join(os.environ.get("CALLS_DIR") or os.path.join(os.path.dirname(__file__), "calls"), "outbox")
SEND_SMS = os.environ.get("SEND_SMS") == "1"     # off by default (tests and simulations never text anyone)

_sms_sender: Callable[[str, str], None] | None = None


def set_sms_sender(fn: Callable[[str, str], None] | None) -> None:
    """Register fn(to, text) to send texts. It may raise; a failed text is logged and never loses a call."""
    global _sms_sender
    _sms_sender = fn


def send_sms(to: str, text: str, slug: str = "") -> bool:
    """Send one text through the registered sender. True if it went out. Never raises."""
    if _sms_sender is None:
        log.info("sms (no sender registered) to %s: %s", to, text.splitlines()[0] if text else "")
        return False
    try:
        _sms_sender(to, text)
        return True
    except Exception as e:
        log.error("a text failed: %s", type(e).__name__)
        return False


def with_business(business: dict, text: str) -> str:
    """The shared mobile means the reader must see which business this is: prefix the name if the text doesn't already say it."""
    name = (business.get("name") or "").strip()
    return text if not name or name.lower() in text.lower() else f"{name}: {text}"


def _write(name: str, text: str) -> str:
    os.makedirs(OUTBOX, exist_ok=True)
    path = os.path.join(OUTBOX, f"{name}.txt")
    with open(path, "w") as f:
        f.write(text.rstrip() + "\n")
    return path


def alert(name: str, text: str) -> str:
    """Something an operator must see (a call to an unknown number, a provider failure): logged at ERROR and written to
    calls/outbox/ALERT-<name>.txt. Returns the path."""
    log.error("ALERT %s: %s", name, text.splitlines()[0] if text else "")
    return _write(f"ALERT-{name}", text)


def summary_text(business: dict, record: dict) -> str:
    """The message the tradie gets after a call (callwords.py): "Sam called about a leak", where and when, the
    number to call back, then the rest of what Jessa saved. Ends with the business ("- Ridgeline Plumbing")."""
    job = record.get("job")
    lines = [callwords.headline(record)]
    ww = callwords.where_when(record)
    if ww:
        lines.append(ww)
    if job:
        lines.append(f"Call back: {callguard.callback_line(job, record.get('caller_number', ''))}")
    elif callwords.number(record):
        lines.append(f"Call back: {callwords.number(record)}")
    summary = record.get("summary", "").strip()
    detail = [summary] if summary else []
    if job:
        detail.append(f"Problem: {job['problem']}")
        if job.get("address"):
            detail.append(f"Address: {job['address']}")
        if job.get("notes"):
            detail.append(f"Notes: {job['notes']}")
    t = record.get("transfer")
    if t and t.get("mode") == "warm" and t.get("answered"):        # TRANSFER_MODE=warm (transfer.py)
        detail.append(f"Put through to you: {t['reason']}")
    elif t and t.get("mode") == "warm" and t.get("attempted"):
        detail.append(f"URGENT, you missed the transfer: {t['reason']}")
    elif t:
        detail.append(f"Asked to be put through to you: {t['reason']}")
    if detail:
        lines += [""] + detail
    name = (business.get("name") or "").strip()
    if name:
        lines += ["", f"\u2013 {name}"]
    return "\n".join(lines)


def send_summary(business: dict, record: dict) -> str:
    """Write the notification to the outbox (and text it once SMS is wired). Returns the outbox path."""
    text = summary_text(business, record)
    path = _write(record["room"], text)
    to = business.get("notify", {}).get("sms")
    if SEND_SMS and to and not business.get("unmatched"):
        send_sms(to, with_business(business, text))
    return path


def missed_call_text(business: dict, now=None) -> str:
    """The text-back for a call nobody answered ('callback' says when, from the opening hours). Always names the business."""
    when = businesses.open_status(business, now)["callback"]
    return with_business(business, business["missed_call_textback"].format(owner=business["owner"], name=business["name"], when=when))


def _mobile(n: str) -> str:
    d = "".join(c for c in (n or "") if c.isdigit())
    d = "0" + d[2:] if d.startswith("61") else d
    return d if len(d) == 10 and d.startswith("04") else ""


# Missed-call text-back is OFF for every business (2026-11-25: "it's stupid to get the text from shared! it should be coming
# from the trade itself! and if we cant do it better to remove that part"). Callers must never get a text from our shared number.
# The code stays for when each tradie has their own number: then set MISSED_CALL_TEXTBACK=on AND textback_enabled True per business.
TEXTBACK_ON = os.environ.get("MISSED_CALL_TEXTBACK", "off").strip().lower() in ("1", "on", "true", "yes")


def textback_allowed(business: dict) -> bool:
    return TEXTBACK_ON and business.get("textback_enabled") is True and not business.get("unmatched")


def should_text_back(business: dict, record: dict) -> bool:
    """A caller who hung up before Jessa got anything: no job, no transfer, they said at most one thing, and they rang from a mobile.
    Never while the text-back is off (textback_allowed)."""
    if not textback_allowed(business):
        return False
    if record.get("job") or record.get("transfer") or record.get("ended_by") != "caller":
        return False
    said = [t for t in record.get("transcript", []) if t.get("role") == "caller"]
    return len(said) <= 1 and bool(_mobile(record.get("caller_number", "")))


def send_missed_call_textback(business: dict, to: str, now=None) -> str:
    """Text a missed caller back, at most once per caller per day. Written to the outbox either way. Returns the outbox path ("" if skipped)."""
    if not textback_allowed(business):                  # off for everyone until each tradie texts from their own number
        return ""
    text = missed_call_text(business, now)
    local = businesses.now_local(business, now)
    digits = "".join(c for c in to if c.isdigit())
    if os.path.isdir(OUTBOX) and any(f.startswith(f"missed-{local:%Y%m%d}-") and f.endswith(f"-{digits}-{business.get('slug', '')}.txt")
                                     for f in os.listdir(OUTBOX)):
        return ""                                       # already texted today
    path = _write(f"missed-{local:%Y%m%d-%H%M%S}-{digits}-{business.get('slug', '')}", f"To: {to}\n\n{text}")
    if SEND_SMS:
        send_sms(to, text, slug=business.get("slug", ""))
    return path
