"""The job, from the transcript, after the call (JOB_SAVE=after, the default with JESSA_BRAIN=new; 2026-11-26).

During the call Jessa has no save_job tool: she takes the details, reads the number back, sums up and says goodbye, with no
tool round to wait on. When the call ends, callrecord.write_record() calls extract() first, before the summary, the memory and
the push, and puts its answer in record["job"] with the same fields save_job wrote (name, suburb, problem, urgency,
callback_number, callback_source, callback_time, address, notes, saved_at), so everything that reads the job is unchanged.

    The model   one request, JSON out, on the call's own text model: DeepSeek V4.1 Flash on OpenRouter, pinned to the fast
                hosts with thinking off (providers.openrouter_provider, the same privacy settings: zero retention, no data
                collection). If that fails, one more try with OpenRouter's normal routing (still zero retention), all inside
                JOB_EXTRACT_TIMEOUT_S (10 s).
    The number  the number she read back and the caller confirmed, as digits, checked by callguard.resolve_callback exactly as
                save_job did; "caller ID" only when the caller agreed to the number they rang from. A partial or unclear
                number is left empty, never guessed.
    No job      wrong numbers, spam, hang-ups and silent calls give {"job": null}, so no job, as before.
    Suburb      checked against every Victorian suburb (suburbs.fix): a near-miss the caller said as a place ("Carson" ->
                Carlton) is fixed, with "heard as Carson" in the notes; real suburbs, the caller's name and anything unclear
                are left as they are.
    Failure     timeout or a bad answer: no job, the transcript is still in the record, and the call record gets an error
                (record["errors"], so the alert goes out) instead of an invented job.
"""
from __future__ import annotations

import asyncio, datetime, json, logging, os, time

import callguard, providers

log = logging.getLogger("receptionist.jobextract")

TIMEOUT_S = float(os.environ.get("JOB_EXTRACT_TIMEOUT_S", "10") or 10)
FIELDS = ("name", "suburb", "problem", "urgency", "callback_number", "callback_time", "address", "notes")
URGENCY = ("emergency", "urgent", "routine")

RULES = """You read the transcript of a phone call that {me}, the AI receptionist for {business} ({trade}, owned by {owner}), took.
Write down the job or message for {owner}. Reply with JSON only.

{cid_line}

Reply {{"job": null}} when there is nothing for {owner} to act on: a wrong number, spam or a recorded sales message, a hang-up or
silence before the caller said what they wanted, or the caller only asked a question that was fully answered and left no details.
Otherwise reply {{"job": {{"name": "", "suburb": "", "problem": "", "urgency": "", "callback_number": "", "callback_time": "", "address": "", "notes": ""}}}}:
- name: the caller's name as they gave it (first name is enough).
- suburb: the suburb the job is in.
- problem: what they need, in a few plain words, e.g. "burst pipe under the kitchen sink".
- urgency: "emergency" for {emergencies} or anything dangerous right now; "urgent" if it has to be seen today; else "routine".
- callback_number: the number {owner} should ring, as digits. Take the number the receptionist read back and the caller confirmed
  (with any correction they made); if it was never read back, the number the caller gave. {cid_rule} Never a partial number, never
  a guess: if the number is incomplete or unclear, "".
- callback_time: when they'd like {owner} to ring, in their words, e.g. "after 3", "this arvo"; "" if they didn't say. A day or
  time they asked for a visit is not the callback time: put it in notes ("asked for Thursday 10am").
- address: the street address, only if they gave one.
- notes: anything else {owner} should know that the caller said (e.g. "follow-up: nobody came last time", brand or model,
  access, a requested visit time), short; "" if nothing. Only what the caller said or agreed to, never what the receptionist
  only asked about (if she asked for photos and the caller didn't say yes, leave photos out).
A sales call or someone who just wants {owner} to ring them, with a name or number, is a job too (problem: what it's about).
Use only what was said on this call. Never invent or fill in a detail: a field that wasn't said is "". The receptionist's own
example names, suburbs and numbers don't count; only the caller's."""

CID_LINE = "The caller's number shows on this call: it ends in {last3}."
CID_RULE = ('Write "caller ID" when the caller agreed to be called back on the number they\'re calling from, or the receptionist '
            "said they'd be called on the number ending {last3} and the caller didn't give a different one.")
NO_CID_LINE = "The caller's number does not show on this call: the only callback number is one the caller said."


def transcript_text(transcript: list[dict]) -> str:
    return "\n".join(f"{'Caller' if t.get('role') == 'caller' else 'Receptionist'}: {t.get('text', '')}" for t in transcript)


def messages(business: dict, transcript: list[dict], caller_id: str = "") -> list[dict]:
    last3 = callguard.spoken(callguard.last3(caller_id)) if caller_id else ""
    import starter_examples
    emerg = starter_examples.emergencies(business)
    system = RULES.format(
        me=business.get("receptionist_name") or "the receptionist", business=business.get("name") or "the business",
        trade=business.get("trade") or "a trade business", owner=business.get("owner") or "the owner",
        emergencies=", ".join(emerg) if emerg else "a burst pipe, flooding, a gas smell, no water at all, sparking or no power",
        cid_line=CID_LINE.format(last3=last3) if caller_id else NO_CID_LINE,
        cid_rule=CID_RULE.format(last3=last3) if caller_id else 'There is no caller ID on this call, so never write "caller ID".')
    return [{"role": "system", "content": system},
            {"role": "user", "content": "Call transcript:\n" + transcript_text(transcript)}]


def model_name() -> str:
    m = os.environ.get("JOB_EXTRACT_MODEL", "").strip()
    if m:
        return m
    p, m = providers.llm_primary()
    return m if p == "openrouter" else providers.DEFAULT_LLM_MODELS["openrouter"]


def _client():
    from openai import AsyncOpenAI
    return AsyncOpenAI(base_url="https://openrouter.ai/api/v1", api_key=os.environ.get("OPENROUTER_API_KEY") or "unset",
                       max_retries=0)


def _clean(s) -> str:
    return " ".join(str(s or "").split()).strip()


def to_job(raw: dict | None, caller_id: str = "") -> dict | None:
    """The model's {"job": ...} -> the record's job (save_job's fields), or None for no job. The number goes through
    callguard.resolve_callback as save_job's did: a partial or unclear one is dropped, never kept."""
    j = (raw or {}).get("job") if isinstance(raw, dict) else None
    if not isinstance(j, dict):
        return None
    job = {k: _clean(j.get(k)) for k in FIELDS}
    if not any(job[k] for k in ("name", "suburb", "problem", "callback_number", "address")):
        return None                                     # an empty job is no job
    job["urgency"] = job["urgency"].lower() if job["urgency"].lower() in URGENCY else "routine"
    number, source = callguard.resolve_callback(job["callback_number"], caller_id)
    if source == "invalid":
        log.warning("job extract: callback number %r not usable; saved with no number", job["callback_number"])
    job["callback_number"] = number
    job["callback_source"] = source if number else "none"
    job["saved_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    order = ("name", "suburb", "problem", "urgency", "callback_number", "callback_source", "callback_time", "address", "notes", "saved_at")
    return {k: job[k] for k in order}


def fix_suburb(job: dict | None, transcript: list[dict]) -> dict | None:
    """The job with its suburb checked against the Victorian list (suburbs.fix); a changed one keeps the original in notes."""
    if not job or not job.get("suburb"):
        return job
    try:
        import suburbs
        fixed, was = suburbs.fix(job["suburb"], job.get("name", ""), transcript)
    except Exception as e:                     # the list missing or unreadable: keep the job as it came
        log.warning("suburb check skipped: %s", type(e).__name__)
        return job
    if was:
        note = f"suburb heard as {was}"
        job["notes"] = f"{job['notes']}; {note}" if job.get("notes") else note
        log.info("job extract: suburb %r -> %r", was, fixed)
    job["suburb"] = fixed
    return job


async def _ask(client, msgs: list[dict], pinned: bool, timeout: float) -> tuple[dict, dict]:
    route = providers.openrouter_provider()
    if not pinned:
        route = {k: v for k, v in route.items() if k not in ("order", "allow_fallbacks", "only")}
    r = await asyncio.wait_for(client.chat.completions.create(
        model=model_name(), temperature=0, max_tokens=400, messages=msgs, response_format={"type": "json_object"},
        extra_body={"provider": route, "reasoning": {"enabled": False}, "usage": {"include": True}}), timeout)
    text = (r.choices[0].message.content or "").strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    u = getattr(r, "usage", None)
    usage = {"prompt_tokens": getattr(u, "prompt_tokens", None), "out": getattr(u, "completion_tokens", None),
             "cost": getattr(u, "cost", None) if u is not None else None, "by": getattr(r, "provider", None)}
    if usage["cost"] is None and u is not None:
        usage["cost"] = (getattr(u, "model_extra", None) or {}).get("cost")
    return json.loads(text), usage


async def extract(business: dict, transcript: list[dict], caller_id: str = "", *, client=None,
                  timeout: float | None = None) -> tuple[dict | None, dict]:
    """(the job or None, info) for one ended call. info: {"status": ok|no_job|no_words|failed: <why>, "s", "cost", ...}.
    Never raises."""
    t0 = time.monotonic()
    if not any(t.get("role") == "caller" and (t.get("text") or "").strip() for t in transcript or []):
        return None, {"status": "no_words", "s": 0.0}
    timeout = TIMEOUT_S if timeout is None else timeout
    msgs = messages(business, transcript, caller_id)
    client = client or _client()
    err = ""
    for pinned in (True, False):
        left = timeout - (time.monotonic() - t0)
        if left <= 0.5:
            break
        try:
            raw, usage = await _ask(client, msgs, pinned, left)
            job = fix_suburb(to_job(raw, caller_id), transcript)
            info = {"status": "ok" if job else "no_job", "s": round(time.monotonic() - t0, 2), "pinned": pinned, **usage}
            log.info("job extract %s in %.2fs (%s): %s", info["status"], info["s"], usage.get("by"), json.dumps(job))
            return job, info
        except Exception as e:                         # timeout, host down, not JSON: try once more, then give up
            err = f"{type(e).__name__}: {str(e)[:160]}"
            log.warning("job extract failed (%s hosts): %s", "pinned" if pinned else "any", err)
    return None, {"status": "failed: " + (err or "timeout"), "s": round(time.monotonic() - t0, 2)}
