"""Write a call record (calls/<date>/<room>.json) and an LLM summary for the tradie when a call ends.
With JOB_SAVE=after (providers.job_save) the job is first read from the transcript (jobextract.py), so the summary,
memory, SMS and push all see it.

calls/ holds customer data, so it is gitignored.
"""
import datetime, json, os
import businesses, callguard, memory, notify

CALLS = os.environ.get("CALLS_DIR") or os.path.join(os.path.dirname(__file__), "calls")   # CALLS_DIR: the comparison harness keeps its test calls apart
SUMMARY_MODEL = os.environ.get("SUMMARY_MODEL", "gpt-4.1-mini")


def transcript_from_history(history) -> list[dict]:
    out = []
    for it in history.items:
        if getattr(it, "type", "") == "message" and it.role in ("user", "assistant"):
            text = (it.text_content or "").strip()
            if text and not (out and out[-1]["role"] == ("caller" if it.role == "user" else "receptionist") and out[-1]["text"] == text):
                out.append({"role": "caller" if it.role == "user" else "receptionist", "text": text,
                            "at": datetime.datetime.fromtimestamp(it.created_at, datetime.timezone.utc).isoformat()})
    return out


def tool_calls_from_history(history) -> list[dict]:
    return [{"name": it.name, "arguments": it.arguments, "at": datetime.datetime.fromtimestamp(
        it.created_at, datetime.timezone.utc).isoformat()} for it in history.items if getattr(it, "type", "") == "function_call"]


def fallback_summary(business: dict, record: dict) -> str:
    j = record.get("job")
    if j:
        return (f"{j['name']} in {j['suburb']}: {j['problem']}. Call back: {callguard.callback_line(j, record.get('caller_number', ''))}"
                f" ({j['callback_time']}).")
    return "No job details were taken."


SUMMARY_RULES = (
    "You write the text message {owner}, a {trade} business owner, gets after a call "
    "his AI receptionist took. 2 or 3 short plain lines, Australian English, no markdown, no emojis. "
    "First line: who, suburb and what the problem is. Then urgency if it matters, then the callback number "
    "and when to ring. Use only facts from the call. If no job was taken, say why in one line. "
    "The callback number is ONLY the saved job record's callback_number, copied exactly: never a number from the transcript, "
    "never shortened or completed. If the record has no callback_number, write \"No callback number given\".")


async def summarise(business: dict, record: dict, memory_note: dict | None = None, with_facts: bool = False) -> tuple[str, dict | None]:
    """(the tradie's text message, the caller facts for memory.py or None). with_facts asks the SAME call for the facts too
    (JSON out), so returning-caller memory costs no second model call."""
    if not any(t["role"] == "caller" for t in record["transcript"]):
        return "Nobody spoke on this call.", None
    try:
        from openai import AsyncOpenAI
        text = "\n".join(f"{t['role'].title()}: {t['text']}" for t in record["transcript"])
        saved = json.dumps(record.get("job"), indent=1) if record.get("job") else "none"
        if record.get("job") and not record["job"].get("callback_number"):
            saved += "\n(No valid callback number was given on this call.)"
        system = SUMMARY_RULES.format(owner=business["owner"], trade=business["trade"])
        extra = {}
        if with_facts:
            system += ('\n\nReply with JSON only: {"summary": <that text message>, "caller": {...}}.\n' + memory.fact_prompt(memory_note))
            extra = {"response_format": {"type": "json_object"}}
        r = await AsyncOpenAI().chat.completions.create(
            model=SUMMARY_MODEL, temperature=0.2, max_tokens=400 if with_facts else 200, **extra,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": f"Call transcript:\n{text}\n\nSaved job record: {saved}"}])
        out = r.choices[0].message.content.strip()
        if not with_facts:
            return out, None
        try:
            data = json.loads(out)
        except ValueError:
            return (out if not out.startswith("{") else fallback_summary(business, record)), None
        facts = data.get("caller") if isinstance(data.get("caller"), dict) else None
        return (str(data.get("summary") or "").strip() or fallback_summary(business, record)), facts
    except Exception as e:                     # never lose a call because the summary failed
        return fallback_summary(business, record) + f" (auto-summary failed: {type(e).__name__})", None


async def write_record(business: dict, state, history, room_name: str, mode: str = "") -> dict:
    ended = datetime.datetime.now(datetime.timezone.utc)
    started = state.started
    transcript = transcript_from_history(history)
    job, extracted = state.job, None
    import jobextract, providers       # here, not at the top: the chat server imports this file without the agent's models
    if job is None and providers.job_save() == "after":
        # JOB_SAVE=after: no save_job during the call; the job comes from the transcript now, before the summary, memory and push
        job, extracted = await jobextract.extract(business, transcript, callguard.caller_id(state.caller_number))
    t = getattr(state, "transfer", None)
    if t and t.get("mode") == "warm":            # TRANSFER_MODE=warm (transfer.py): how long they talked; a failed one is urgent
        import transfer
        transfer.finalise(t, ended)
        if t.get("urgent") and job and job.get("urgency") == "routine":
            job = {**job, "urgency": "urgent"}
    record = {
        "business": business["slug"], "room": room_name, "mode": mode,
        "started_at": started.isoformat(), "ended_at": ended.isoformat(),
        "duration_s": round((ended - started).total_seconds(), 1),
        "caller_number": state.caller_number, "dialled_number": state.dialled_number,
        "transcript": transcript, "tool_calls": tool_calls_from_history(history),
        "job": job, "transfer": state.transfer,
        "ended_by": "receptionist" if state.agent_hung_up else "caller",
        # why it ended when Jessa hung up: goodbye | silence | max_duration | provider_failure | transferred | transfer_failed (empty if the caller hung up)
        "ended_reason": getattr(state, "ended_reason", "") or ("" if state.agent_hung_up else "caller"),
        "first_word_s": getattr(state, "first_word_s", None),     # seconds from the job starting to Jessa's first audio
        "errors": list(getattr(state, "errors", []) or []),       # provider failures and stalls during the call
    }
    if extracted is not None:
        record["job_extract"] = extracted
        if extracted["status"].startswith("failed"):    # no job rather than a guessed one; the alert says why
            record["errors"].append({"kind": "job_extract", "detail": extracted["status"],
                                     "at": datetime.datetime.now(datetime.timezone.utc).isoformat()})
    record["outcome"] = ("emergency_transfer_requested" if state.transfer
                         else "job_taken" if job
                         else "provider_failure" if record["ended_reason"] == "provider_failure"
                         else "no_job_taken")
    if business.get("unmatched"):
        record["unmatched"] = True        # a phone call to a number no business owns: see notify.alert_unmatched
    remember = (memory.enabled() and bool(memory.e164(state.caller_number))     # withheld numbers and web calls: no memory
                and not business.get("unmatched"))
    record["summary"], facts = await summarise(business, record, memory.get(business["slug"], state.caller_number) if remember else None,
                                               with_facts=remember)
    if remember:
        try:
            record["memory"] = memory.remember_call(business, record, facts, forget_requested=getattr(state, "forget_caller", False),
                                                       linked=getattr(state, "linked_note", None))
        except Exception as e:                 # memory is a nice-to-have: never lose the call record over it
            record["memory"] = f"failed: {type(e).__name__}"
    day = businesses.now_local(business, started).strftime("%Y-%m-%d")
    os.makedirs(os.path.join(CALLS, day), exist_ok=True)
    path = os.path.join(CALLS, day, f"{room_name}.json")
    with open(path, "w") as f:
        json.dump(record, f, indent=2)
    if record.get("unmatched"):
        record["alert"] = notify.alert(f"unmatched-{room_name}", f"UNMATCHED NUMBER: a call to {state.dialled_number or '(no dialled number)'} "
                                       "matched no business and was answered by the neutral message-taker.\n\n" + notify.summary_text(business, record))
    if record["errors"]:
        record["alert_errors"] = notify.alert(f"errors-{room_name}", "Provider failures or stalls on this call:\n" +
                                              "\n".join(f"- {e.get('kind')}: {e.get('detail', '')}" for e in record["errors"]))
    record["outbox"] = notify.send_summary(business, record)
    if notify.should_text_back(business, record):
        record["textback"] = notify.send_missed_call_textback(business, record["caller_number"])
    with open(path, "w") as f:
        json.dump(record, f, indent=2)
    return record
