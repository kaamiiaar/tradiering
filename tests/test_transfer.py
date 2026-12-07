"""Warm transfer to the owner's mobile (transfer.py, TRANSFER_MODE=warm; off by default). LiveKit's API is mocked:
no keys, no network, no real call.
   .venv/bin/python -m unittest tests.test_transfer -v
"""
import asyncio, copy, datetime, os, tempfile, time, unittest
from types import SimpleNamespace as NS
from unittest import mock

from livekit import api

import businesses, callguard, transfer

BIZ = copy.deepcopy(businesses.load_business("ridgeline-plumbing"))
BIZ.update(owner_mobile="0491 570 156", phone_number="+61370100386")   # ACMA fiction range (fictional)
OLD_LINE = ("Noted. Tell the caller once that you're calling Dave now and he'll call them back within 15 minutes "
            "(don't repeat it if you've already said it), then say goodbye and call end_call.")


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def sip_error(code: int, phrase: str = "") -> api.SipCallError:
    return api.SipCallError("unavailable", "call failed", status=503,
                            metadata={"sip_status_code": str(code), "sip_status": phrase})


class FakeSip:
    def __init__(self, error: BaseException | None = None, delay: float = 0):
        self.error, self.delay, self.requests = error, delay, []

    async def create_sip_participant(self, req):
        self.requests.append(req)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return NS(participant_identity=req.participant_identity)


class FakeRoomApi:
    def __init__(self, move_error=None):
        self.moves, self.deleted, self.move_error = [], [], move_error

    async def move_participant(self, req):
        if self.move_error:
            raise self.move_error
        self.moves.append((req.room, req.identity, req.destination_room))

    async def delete_room(self, req):
        self.deleted.append(req.room)


def fake_lk(error=None, move_error=None, delay=0):
    return NS(sip=FakeSip(error, delay), room=FakeRoomApi(move_error))


class FakeConsult:
    def __init__(self, verdict="yes", open_error=None):
        self.verdict, self.open_error = verdict, open_error
        self.opened = self.closed = None
        self.said = []

    async def open(self, room):
        if self.open_error:
            raise self.open_error
        self.opened = room

    async def whisper_and_wait(self, text, timeout):
        self.said.append(text)
        return self.verdict

    async def close(self):
        self.closed = True


def go(lk, consult, **kw):
    return run(transfer.attempt(lk, consult, caller_room="call-x", dest="+61491570156", caller_id="+61370100386",
                                trunk="ST_out", line="Hi Dave", ring=20, confirm=10, **kw))


class Rules(unittest.TestCase):
    def test_off_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TRANSFER_MODE", None)
            self.assertFalse(transfer.enabled())
        with mock.patch.dict(os.environ, {"TRANSFER_MODE": "warm"}):
            self.assertTrue(transfer.enabled())

    def test_only_the_owners_own_australian_number(self):
        self.assertEqual(transfer.destination(BIZ), "+61491570156")
        self.assertEqual(transfer.destination({"owner_mobile": "(03) 9123 4567"}), "+61391234567")
        for bad in ("", "+61400000000", "0412", "+447700900123", "1300 123 456", None, "000"):
            self.assertEqual(transfer.destination({"owner_mobile": bad}), "", bad)

    def test_the_tool_takes_no_number(self):
        import agent
        import inspect
        self.assertEqual([p for p in inspect.signature(agent.Receptionist.transfer_to_owner).parameters
                          if p not in ("self", "ctx")], ["reason"])

    def test_caller_id_is_the_business_number(self):
        self.assertEqual(transfer.from_number(BIZ), "+61370100386")
        with mock.patch.dict(os.environ, {"LIVEKIT_SIP_NUMBER": ""}):
            self.assertEqual(transfer.from_number({"phone_number": ""}), "")

    def test_failure_reasons(self):
        self.assertEqual(transfer.failure_reason(sip_error(486, "Busy Here")), "busy")
        self.assertEqual(transfer.failure_reason(sip_error(480)), "no_answer")
        self.assertEqual(transfer.failure_reason(sip_error(408)), "no_answer")
        self.assertEqual(transfer.failure_reason(sip_error(603)), "declined")
        self.assertEqual(transfer.failure_reason(sip_error(404)), "bad_number")
        self.assertEqual(transfer.failure_reason(sip_error(503)), "sip_503")
        self.assertEqual(transfer.failure_reason(asyncio.TimeoutError()), "no_answer")
        self.assertEqual(transfer.failure_reason(api.TwirpError("deadline_exceeded", "x", status=504)), "no_answer")
        self.assertEqual(transfer.failure_reason(RuntimeError("boom")), "error")

    def test_what_the_owner_said(self):
        for text, want in [("Yeah righto, put them through", "yes"), ("yep", "yes"), ("No worries", "yes"),
                           ("Nah, take a message", "no"), ("Yeah nah, I'm on a roof", "no"), ("Can't right now", "no"),
                           ("Hi, you've reached Dave, leave a message after the beep", "voicemail"),
                           ("The person you are calling is not available", "voicemail"),
                           ("Welcome to Telstra MessageBank", "voicemail"), ("Dave speaking", ""), ("", "")]:
            self.assertEqual(transfer.classify(text), want, text)

    def test_whisper(self):
        line = transfer.whisper(BIZ, {"name": "Tom", "suburb": "Preston"}, "", "burst pipe, kitchen flooding")
        self.assertIn("Hi Dave", line)
        self.assertIn("Tom in Preston: burst pipe, kitchen flooding.", line)
        self.assertIn("press 1", line)
        self.assertIn("A caller on 0491 571 266", transfer.whisper(BIZ, None, "0491 571 266", "wants Dave"))


class Attempt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loops-")
        self.env = mock.patch.dict(os.environ, {"TRANSFER_MIN_ANSWER_S": "0", "TRANSFER_LOOP_DIR": self.tmp})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_hold_music_stops_when_the_owner_picks_up_before_the_whisper(self):
        order = []
        c = FakeConsult("yes")
        real = c.whisper_and_wait

        async def whisper(text, timeout):
            order.append("whisper")
            return await real(text, timeout)
        c.whisper_and_wait = whisper

        async def answered():
            order.append("music off")
        self.assertTrue(go(fake_lk(), c, on_answered=answered).answered)
        self.assertEqual(order, ["music off", "whisper"])

    def test_instant_answer_is_a_forwarding_loop_not_the_owner(self):
        with mock.patch.dict(os.environ, {"TRANSFER_MIN_ANSWER_S": "1.0"}):
            lk, c = fake_lk(), FakeConsult("yes")
            res = go(lk, c)
        self.assertEqual((res.answered, res.reason), (False, "forwarded_to_jessa"))
        self.assertEqual((lk.room.moves, c.said), ([], []))           # never whispered, never put through
        self.assertEqual(lk.room.deleted, ["call-x-owner"])

    def test_leg_forwarded_back_to_our_number_is_no_answer(self):
        # the owner's mobile rang out and forwarded our leg to the Jessa number: the inbound side refused it and marked it
        lk, c = fake_lk(delay=0.05), FakeConsult("hung_up")

        async def main():
            async def mark():
                await asyncio.sleep(0.01)
                transfer.mark_loop("+61370100386")
            asyncio.ensure_future(mark())
            return await transfer.attempt(lk, c, caller_room="call-x", dest="+61491570156", caller_id="+61370100386",
                                          trunk="ST_out", line="x", ring=20)
        res = run(main())
        self.assertEqual((res.answered, res.reason), (False, "forwarded_to_jessa"))
        self.assertEqual(lk.room.moves, [])

    def test_answered_and_yes_puts_them_through(self):
        lk, c = fake_lk(), FakeConsult("yes")
        res = go(lk, c)
        self.assertEqual((res.answered, res.reason), (True, "answered"))
        req = lk.sip.requests[0]
        self.assertEqual((req.sip_call_to, req.sip_number, req.sip_trunk_id, req.room_name), ("+61491570156", "+61370100386",
                                                                                              "ST_out", "call-x-owner"))
        self.assertTrue(req.wait_until_answered)
        self.assertEqual(req.ringing_timeout.seconds, 20)
        self.assertEqual(lk.room.moves, [("call-x-owner", transfer.OWNER_IDENTITY, "call-x")])
        self.assertEqual(c.said, ["Hi Dave"])
        self.assertTrue(c.closed)
        self.assertEqual(lk.room.deleted, ["call-x-owner"])     # the empty consult room only; the owner was moved out first

    def test_no_answer(self):
        lk, c = fake_lk(sip_error(480, "Temporarily Unavailable")), FakeConsult()
        res = go(lk, c)
        self.assertEqual((res.answered, res.reason, res.answer_s), (False, "no_answer", None))
        self.assertEqual((lk.room.moves, lk.room.deleted, c.said), ([], ["call-x-owner"], []))

    def test_busy(self):
        lk = fake_lk(sip_error(486, "Busy Here"))
        self.assertEqual(go(lk, FakeConsult()).reason, "busy")
        self.assertEqual(lk.room.deleted, ["call-x-owner"])

    def test_dial_error(self):
        lk = fake_lk(RuntimeError("trunk not found"))
        res = go(lk, FakeConsult())
        self.assertEqual((res.answered, res.reason), (False, "error"))
        self.assertIn("trunk not found", res.detail)

    def test_voicemail_or_no_reply_hangs_up_the_owner_leg(self):
        for verdict, reason in (("voicemail", "voicemail"), ("", "not_confirmed"), ("no", "declined"), ("hung_up", "hung_up")):
            lk, c = fake_lk(), FakeConsult(verdict)
            res = go(lk, c)
            self.assertEqual((res.answered, res.reason), (False, reason), verdict)
            self.assertIsNotNone(res.answer_s)
            self.assertEqual((lk.room.moves, lk.room.deleted), ([], ["call-x-owner"]))

    def test_merge_failure_is_a_failure(self):
        lk = fake_lk(move_error=RuntimeError("move not enabled"))
        res = go(lk, FakeConsult("yes"))
        self.assertEqual((res.answered, res.reason), (False, "error"))
        self.assertEqual(lk.room.deleted, ["call-x-owner"])

    def test_consult_room_failure(self):
        lk = fake_lk()
        res = go(lk, FakeConsult(open_error=RuntimeError("no url")))
        self.assertEqual(res.reason, "error")
        self.assertEqual(lk.sip.requests, [])                    # never rang the owner

    def test_caller_hangs_up_while_it_rings(self):
        lk, c = fake_lk(delay=5), FakeConsult()

        async def main():
            t = asyncio.ensure_future(transfer.attempt(lk, c, caller_room="call-x", dest="+61491570156",
                                                       caller_id="+61370100386", trunk="ST_out", line="x", ring=20))
            await asyncio.sleep(0.05)
            t.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await t
        run(main())
        self.assertEqual(lk.room.deleted, ["call-x-owner"])      # the owner's phone stops ringing


class Loop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="loops-")
        self.env = mock.patch.dict(os.environ, {"TRANSFER_LOOP_DIR": self.tmp, "TRANSFER_OWN_NUMBERS": "0370100386",
                                                "LIVEKIT_SIP_NUMBER": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_a_call_from_our_own_number_is_a_loop(self):
        self.assertTrue(transfer.is_loop_call("+61370100386"))
        self.assertTrue(transfer.is_loop_call("sip:61370100386@carrier"))
        self.assertFalse(transfer.is_loop_call("+61491571266"))         # a real caller
        self.assertFalse(transfer.is_loop_call("anonymous"))

    def test_any_business_number_is_ours(self):
        with mock.patch.dict(os.environ, {"TRANSFER_OWN_NUMBERS": ""}), \
                mock.patch.object(businesses, "by_number", lambda n: {"slug": "x"} if n.endswith("370100399") else None):
            self.assertTrue(transfer.is_loop_call("03 7010 0399"))
            self.assertFalse(transfer.is_loop_call("0491 571 266"))

    def test_marker_seen_only_after_dialling(self):
        t0 = time.monotonic()
        self.assertFalse(transfer.loop_seen_since("+61370100386", t0))
        transfer.mark_loop("+61370100386")
        self.assertTrue(transfer.loop_seen_since("+61370100386", t0))
        self.assertFalse(transfer.loop_seen_since("+61370100399", t0))   # another business's leg


class Verdict(unittest.TestCase):
    def consult(self):
        return transfer.Consult(stt=None, vad=None, tts=None)

    def test_hello_yeah_before_the_whisper_is_not_a_yes(self):
        c = self.consult()

        async def main():
            async def playout():
                c._on_words(NS(is_final=True, transcript="Yeah, Dave here"))   # picking up, before hearing who it is
                await asyncio.sleep(0.01)
            return await transfer.wait_verdict(c._q, playout(), 0.05, c._mark_spoken)
        self.assertEqual(run(main()), "")

    def test_yes_after_the_whisper(self):
        c = self.consult()

        async def main():
            async def playout():
                await asyncio.sleep(0.01)

            async def answer():
                await asyncio.sleep(0.03)
                c._on_words(NS(is_final=True, transcript="yep put them through"))
            asyncio.ensure_future(answer())
            return await transfer.wait_verdict(c._q, playout(), 1, c._mark_spoken)
        self.assertEqual(run(main()), "yes")

    def test_voicemail_and_keys_count_at_once(self):
        c = self.consult()

        async def main(event):
            async def playout():
                event()
                await asyncio.sleep(5)
            return await transfer.wait_verdict(c._q, playout(), 1, c._mark_spoken)
        self.assertEqual(run(main(lambda: c._on_words(NS(is_final=True, transcript="Please leave a message after the tone")))),
                         "voicemail")
        c = self.consult()
        self.assertEqual(run(main(lambda: c._on_dtmf(NS(digit="1", code=1)))), "yes")
        c = self.consult()
        self.assertEqual(run(main(lambda: c._on_gone(NS(identity=transfer.OWNER_IDENTITY)))), "hung_up")


# ---- the tool in agent.py ---------------------------------------------------------------------------------------

class Handle:
    def __init__(self, log, text):
        self.log, self.text = log, text

    async def wait_for_playout(self):
        self.log.append(("said", self.text))


class FakeSession:
    def __init__(self):
        self.log = []
        self.input = NS(set_audio_enabled=lambda on: self.log.append(("input", on)))
        self.output = NS(set_audio_enabled=lambda on: self.log.append(("output", on)))
        self.stt = self.vad = self.tts = object()

    def say(self, text, **kw):
        return Handle(self.log, text)


class FakeCtx:
    def __init__(self, said=""):
        self.speech_handle = NS(chat_items=[NS(type="message", role="assistant", text_content=said)] if said else [])

    async def wait_for_playout(self):
        return None


class FakeHold:
    log: list = []

    def __init__(self):
        FakeHold.log.append("new")

    async def start(self, room, session):
        FakeHold.log.append("music on")

    async def stop(self):
        FakeHold.log.append("music off")


CLOSING = "Dave can't pick up right now, I've sent your details through marked urgent, and Dave will call you straight back."


class Tool(unittest.TestCase):
    def setUp(self):
        import agent
        self.agent = agent
        self.session = FakeSession()
        self.handlers, self.deleted = [], []
        FakeHold.log = []

        async def delete_room():
            self.deleted.append(1)
        self.job = NS(room=NS(name="call-x", on=lambda ev, fn: self.handlers.append((ev, fn))), api=fake_lk(),
                      _info=NS(url="wss://x"), delete_room=delete_room)
        self.patches = [mock.patch("livekit.agents.get_job_context", lambda: self.job),
                        mock.patch.object(agent.Receptionist, "session", new=property(lambda s: self.session)),
                        mock.patch.object(transfer, "Hold", FakeHold),
                        mock.patch.object(agent, "hang_up", self.fake_hang_up),
                        mock.patch.dict(os.environ, {"TRANSFER_MODE": "warm", "LIVEKIT_SIP_OUTBOUND_TRUNK": "ST_out"})]
        for p in self.patches:
            p.start()

    async def fake_hang_up(self, state, reason, delay=0.4):
        state.hanging_up = state.agent_hung_up = True
        state.ended_reason = reason
        self.deleted.append(1)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def r(self, biz=BIZ):
        return self.agent.Receptionist(biz, self.agent.CallState(caller_number="+61491571266"))

    def call(self, r, said="", result=None):
        calls = []

        async def fake_attempt(lk, consult, **kw):
            calls.append(kw)
            FakeHold.log.append("ringing")
            if result is None or result.answer_s is not None:
                await kw["on_answered"]()               # the owner picked up (answered, voicemail, declined...)
            return result or transfer.Result(True, "answered", "", 4.2)
        with mock.patch.object(transfer, "attempt", fake_attempt):
            out = run(r.transfer_to_owner(FakeCtx(said), reason="burst pipe"))
        return out, calls

    def test_off_keeps_todays_behaviour(self):
        with mock.patch.dict(os.environ, {"TRANSFER_MODE": "off"}):
            r = self.r()
            out, calls = self.call(r)
        self.assertEqual(out, OLD_LINE)
        self.assertEqual(calls, [])
        self.assertEqual(set(r.state.transfer), {"reason", "owner_mobile", "at"})
        self.assertEqual((self.session.log, FakeHold.log, self.deleted), ([], [], []))

    def test_answered(self):
        r = self.r()
        out, calls = self.call(r)
        self.assertIsNone(out)                                     # no reply: Jessa steps back
        self.assertEqual(calls[0]["dest"], "+61491570156")
        self.assertEqual(calls[0]["caller_id"], "+61370100386")
        self.assertEqual(self.session.log, [("said", "Putting you through to Dave now, one moment."), ("input", False),
                                            ("output", False)])
        self.assertEqual(FakeHold.log, ["new", "music on", "ringing", "music off", "music off"])   # off at the answer
        t = r.state.transfer
        self.assertEqual((t["attempted"], t["answered"], t["result"], t["answer_s"]), (True, True, "answered", 4.2))
        self.assertTrue(r.state.bridged and not r.state.transferring)
        self.assertEqual(self.deleted, [])
        ev, gone = self.handlers[0]
        self.assertEqual(ev, "participant_disconnected")

        async def leave():
            gone(NS(identity="sip_caller"))
            await asyncio.sleep(0.05)
        run(leave())
        self.assertEqual(self.deleted, [1])
        self.assertEqual(r.state.ended_reason, "transferred")

    def test_her_own_putting_you_through_is_not_said_twice(self):
        r = self.r()
        self.call(r, said="Thanks Tom, I'm putting you through to Dave now.")
        self.assertNotIn("said", [k for k, _ in self.session.log])

    def test_each_failure_closes_the_call_in_one_line(self):
        for res in (transfer.Result(False, "no_answer"), transfer.Result(False, "busy"),
                    transfer.Result(False, "voicemail", "", 6.0), transfer.Result(False, "forwarded_to_jessa", "", 0.2),
                    transfer.Result(False, "error", "trunk not found")):
            self.session, self.deleted, FakeHold.log = FakeSession(), [], []
            r = self.r()
            r.state.job = {"name": "Tom", "suburb": "Preston", "problem": "leak", "urgency": "routine"}
            out, _ = self.call(r, result=res)
            self.assertIsNone(out, res.reason)                        # no reply: the conversation isn't reopened
            self.assertEqual(self.session.log[-1], ("said", CLOSING), res.reason)
            self.assertNotIn(("input", True), self.session.log)       # she never listens again
            self.assertEqual((self.deleted, r.state.ended_reason), ([1], "transfer_failed"))
            self.assertEqual(FakeHold.log[:3], ["new", "music on", "ringing"])
            self.assertEqual(FakeHold.log[-1], "music off", res.reason)   # music stopped before the closing line
            t = r.state.transfer
            self.assertEqual((t["attempted"], t["answered"], t["result"], t["urgent"]), (True, False, res.reason, True))
            self.assertEqual(r.state.job["urgency"], "urgent")

    def test_a_job_saved_after_a_failed_transfer_is_urgent_and_no_second_ring(self):
        r = self.r()
        self.call(r, result=transfer.Result(False, "no_answer"))
        run(r.save_job(name="Tom", suburb="Preston", problem="leak", urgency="routine", callback_number="caller ID",
                       callback_time="now"))
        self.assertEqual(r.state.job["urgency"], "urgent")
        out2, calls = self.call(r)
        self.assertEqual((out2, calls), (None, []))

    def test_attempt_raising_is_the_closing_line_not_silence(self):
        r = self.r()

        async def boom(*a, **k):
            raise RuntimeError("bad")
        with mock.patch.object(transfer, "attempt", boom):
            out = run(r.transfer_to_owner(FakeCtx(), reason="x"))
        self.assertIsNone(out)
        self.assertEqual(self.session.log[-1], ("said", CLOSING))
        self.assertEqual(r.state.transfer["result"], "error")
        self.assertEqual(FakeHold.log[-1], "music off")

    def test_nothing_to_dial(self):
        for env, biz, why in (({}, {**BIZ, "owner_mobile": "+61400000000"}, "no_destination"),
                              ({"LIVEKIT_SIP_OUTBOUND_TRUNK": ""}, BIZ, "no_trunk"),
                              ({"LIVEKIT_SIP_NUMBER": ""}, {**BIZ, "phone_number": ""}, "no_caller_id")):
            self.session, self.deleted, FakeHold.log = FakeSession(), [], []
            with mock.patch.dict(os.environ, env):
                r = self.r(biz)
                out, calls = self.call(r)
            self.assertEqual(calls, [], why)
            self.assertEqual(r.state.transfer["result"], "", why)
            self.assertEqual(r.state.transfer["attempted"], False)
            self.assertTrue(r.state.transfer["urgent"])
            self.assertEqual(self.session.log, [("said", CLOSING)])   # no holding line, no music: straight to the close
            self.assertEqual(FakeHold.log, [])


class Record(unittest.TestCase):
    def test_duration_and_urgency_in_the_record(self):
        start = datetime.datetime(2026, 11, 26, 1, 0, tzinfo=datetime.timezone.utc)
        t = {"mode": "warm", "answered": True, "answered_at": start.isoformat()}
        transfer.finalise(t, start + datetime.timedelta(seconds=95))
        self.assertEqual(t["duration_s"], 95.0)
        transfer.finalise(None, start)                               # off mode: nothing to do

    def test_watchdog_timers_resume_after_a_hold(self):
        tm = callguard.CallTimers(0, check_s=15, hangup_s=30, think_stall_s=10)
        tm.agent("thinking", 1)
        self.assertEqual(tm.tick(40), "stall")                       # what a 39 s hold would look like without resume
        tm = callguard.CallTimers(0, check_s=15, hangup_s=30, think_stall_s=10)
        tm.agent("thinking", 1)
        tm.resume(40)
        self.assertIsNone(tm.tick(41))


if __name__ == "__main__":
    unittest.main()


class HoldSoundTest(unittest.TestCase):
    def test_ring_by_default_and_music_on_request(self):
        import transfer
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TRANSFER_HOLD_SOUND", None)
            self.assertEqual(transfer.hold_sound(), "ring")
            self.assertTrue(transfer.hold_file().endswith("ringback_au.wav"))
            self.assertTrue(os.path.exists(transfer.hold_file()))
        with mock.patch.dict(os.environ, {"TRANSFER_HOLD_SOUND": "music"}):
            self.assertTrue(transfer.hold_file().endswith("hold_music.wav"))
