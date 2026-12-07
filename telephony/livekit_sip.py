#!/usr/bin/env python
"""Manage TradieRing's LiveKit SIP setup (inbound trunk, dispatch rule, outbound trunk) for an AU number.

  .venv/bin/python telephony/livekit_sip.py status
  .venv/bin/python telephony/livekit_sip.py inbound  --number +61399999999 --user U --password P [--dry-run]
  .venv/bin/python telephony/livekit_sip.py outbound --address HOST --user U --password P --number +61399999999 [--dry-run]
  .venv/bin/python telephony/livekit_sip.py delete   --trunk ST_xxx | --rule SDR_xxx      (only by id, asks nothing)

Idempotent: `inbound` and `outbound` look the trunk up by name (tradiering-in-<digits> / tradiering-out-<digits>) and
update it in place, so re-running with a new password just changes the password. The dispatch rule is looked up the
same way (tradiering-rule-<digits>).

Secrets: LiveKit keys come from the repo's .env (or the environment). The SIP password is taken from
--password, or the SIP_PASSWORD env var (use that to keep it out of shell history). Passwords are never printed.

How a call reaches the agent: the inbound trunk accepts INVITEs for the number, with digest auth. The dispatch rule is
"individual": every call gets its own room (call-<caller>_<random>). The phone worker runs UNNAMED
(AGENT_NAME empty), so LiveKit's automatic dispatch hands each new room to it, no explicit dispatch needed (named test
workers such as dev-* only get explicit dispatches, so they never take phone calls). If you name the phone worker,
pass --agent-name here. The agent reads the dialled number from `sip.trunkPhoneNumber`
and matches it to businesses/<slug>.json `phone_number` (last 9 digits), and the caller from `sip.phoneNumber`.
"""
import argparse, asyncio, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_FILE = os.environ.get("ENV_FILE") or os.path.join(os.path.dirname(HERE), ".env")


def load_env() -> None:
    if os.path.exists(ENV_FILE):
        for line in open(ENV_FILE):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        if not os.environ.get(k):
            sys.exit(f"missing {k} (set it or put it in {ENV_FILE})")


def e164(n: str) -> str:
    """+61399999999 from +61 3 9999 9999, 03 9999 9999 or 61399999999."""
    d = re.sub(r"[^\d+]", "", n or "")
    if d.startswith("+"):
        out = d
    elif d.startswith("0"):
        out = "+61" + d[1:]
    elif d.startswith("61"):
        out = "+" + d
    else:
        sys.exit(f"can't read {n!r} as an Australian number; use +61...")
    if not re.fullmatch(r"\+61\d{9}", out):
        sys.exit(f"{n!r} gives {out}, which isn't +61 and 9 digits")
    return out


def digits(n: str) -> str:
    return re.sub(r"\D", "", n)


def sip_host() -> str:
    """The project's SIP URI host. LiveKit Cloud's is <sip subdomain>.sip.livekit.cloud, where the subdomain is the PROJECT ID without
    its "p_" (LiveKit Cloud, Settings, Project, "SIP URI"), NOT the subdomain of LIVEKIT_URL: an INVITE to the URL's subdomain gets
    "404 No trunk found" (tested 2026-11-24). Set LIVEKIT_SIP_HOST (.env) to the dashboard's host; without it this guesses."""
    if os.environ.get("LIVEKIT_SIP_HOST"):
        return os.environ["LIVEKIT_SIP_HOST"]
    m = re.match(r"wss?://([^.]+)\.livekit\.cloud", os.environ["LIVEKIT_URL"])
    return f"{m.group(1)}.sip.livekit.cloud (GUESS: set LIVEKIT_SIP_HOST from the dashboard's SIP URI)" if m else "(unknown: set LIVEKIT_SIP_HOST)"


def dur(d) -> str:
    return f"{d.seconds}s" if d and d.seconds else "default"


def show_inbound(t) -> None:
    print(f"  inbound  {t.sip_trunk_id}  {t.name!r}  numbers={list(t.numbers)}  auth={'user ' + t.auth_username if t.auth_username else 'none'}"
          f"  allowed_addresses={list(t.allowed_addresses) or 'any'}  ringing_timeout={dur(t.ringing_timeout)}  max_call={dur(t.max_call_duration)}")


def show_outbound(t) -> None:
    print(f"  outbound {t.sip_trunk_id}  {t.name!r}  address={t.address}  transport={t.transport}  numbers={list(t.numbers)}"
          f"  auth={'user ' + t.auth_username if t.auth_username else 'none'}  country={t.destination_country or '-'}")


def show_rule(r) -> None:
    kind = r.rule.WhichOneof("rule")
    agents = [a.agent_name or "(automatic, unnamed)" for a in r.room_config.agents] if r.HasField("room_config") else []
    prefix = r.rule.dispatch_rule_individual.room_prefix if kind == "dispatch_rule_individual" else ""
    print(f"  rule     {r.sip_dispatch_rule_id}  {r.name!r}  type={kind}  prefix={prefix!r}  trunks={list(r.trunk_ids) or 'all'}"
          f"  explicit_agents={agents or 'none (automatic dispatch)'}  hide_phone_number={r.hide_phone_number}")


async def cmd_status(lk, a) -> None:
    from livekit import api
    ins = (await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())).items
    outs = (await lk.sip.list_outbound_trunk(api.ListSIPOutboundTrunkRequest())).items
    rules = (await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest())).items
    print(f"LiveKit project {os.environ['LIVEKIT_URL']}")
    print(f"SIP URI host (point the carrier here, UDP/TCP 5060 or TLS 5061): {sip_host()}")
    print(f"inbound trunks: {len(ins)}")
    for t in ins: show_inbound(t)
    print(f"outbound trunks: {len(outs)}")
    for t in outs: show_outbound(t)
    print(f"dispatch rules: {len(rules)}")
    for r in rules: show_rule(r)
    if not (ins or outs or rules):
        print("(nothing set up yet)")


async def cmd_inbound(lk, a) -> None:
    from livekit import api
    num = e164(a.number)
    pw = a.password or os.environ.get("SIP_PASSWORD", "")
    if not (a.user or a.allow_ip or a.no_auth):
        sys.exit("give --user and --password (digest auth), --allow-ip (needs LiveKit to enable allowed_addresses), or --no-auth "
                 "(matches on the dialled number only: anyone who knows the project SIP host and the number can ring the agent; "
                 "needed when the carrier's 'URI' route can't send a password)")
    if a.user and not pw:
        sys.exit("need --password or SIP_PASSWORD")
    tname, rname = f"tradiering-in-{digits(num)}", f"tradiering-rule-{digits(num)}"
    # carriers differ in how they write the dialled number (+61..., 61..., 03...), so accept all three; the agent matches on the last 9 digits anyway
    variants = [num, num[1:], "0" + num[3:]]
    trunk = api.SIPInboundTrunkInfo(name=tname, numbers=variants, krisp_enabled=False,
                                    ringing_timeout=_duration(a.ring_timeout), max_call_duration=_duration(a.max_call))
    if a.user:
        trunk.auth_username, trunk.auth_password = a.user, pw
    for ip in a.allow_ip or []:
        trunk.allowed_addresses.append(ip)
    existing = [t for t in (await lk.sip.list_inbound_trunk(api.ListSIPInboundTrunkRequest())).items if t.name == tname]
    if a.dry_run:
        print(f"DRY RUN: would {'update ' + existing[0].sip_trunk_id if existing else 'create'} inbound trunk {tname} for {num}")
        tid = existing[0].sip_trunk_id if existing else "(new trunk id)"
    elif existing:
        tid = existing[0].sip_trunk_id
        await lk.sip.update_inbound_trunk(tid, trunk)
        print(f"updated inbound trunk {tid} ({tname})")
    else:
        tid = (await lk.sip.create_inbound_trunk(api.CreateSIPInboundTrunkRequest(trunk=trunk))).sip_trunk_id
        print(f"created inbound trunk {tid} ({tname})")

    rule = api.SIPDispatchRuleInfo(
        name=rname, trunk_ids=[tid],
        rule=api.SIPDispatchRule(dispatch_rule_individual=api.SIPDispatchRuleIndividual(room_prefix="call-")),
        hide_phone_number=False)
    if a.agent_name:   # only if the phone worker is given a name; an empty name would not target the unnamed worker anyway
        rule.room_config.CopyFrom(api.RoomConfiguration(agents=[api.RoomAgentDispatch(agent_name=a.agent_name)]))
    old = [r for r in (await lk.sip.list_dispatch_rule(api.ListSIPDispatchRuleRequest())).items if r.name == rname]
    if a.dry_run:
        print(f"DRY RUN: would {'update ' + old[0].sip_dispatch_rule_id if old else 'create'} dispatch rule {rname} (individual rooms 'call-*')")
    elif old:
        await lk.sip.update_dispatch_rule(old[0].sip_dispatch_rule_id, rule)
        print(f"updated dispatch rule {old[0].sip_dispatch_rule_id} ({rname})")
    else:
        r = await lk.sip.create_dispatch_rule(api.CreateSIPDispatchRuleRequest(dispatch_rule=rule))
        print(f"created dispatch rule {r.sip_dispatch_rule_id} ({rname})")
    print(f"\nPoint the carrier at: sip:{num}@{sip_host()}  (auth: {'user ' + a.user + ', password hidden' if a.user else 'none (number match only)'})")
    print(f"Make sure businesses/<slug>.json has \"phone_number\": \"{num}\" or the call is answered as 'unmatched'.")


async def cmd_outbound(lk, a) -> None:
    from livekit import api
    num = e164(a.number)
    pw = a.password or os.environ.get("SIP_PASSWORD", "")
    if not (a.user and pw):
        sys.exit("need --user and --password (or SIP_PASSWORD)")
    tname = f"tradiering-out-{digits(num)}"
    transport = {"auto": api.SIPTransport.SIP_TRANSPORT_AUTO, "udp": api.SIPTransport.SIP_TRANSPORT_UDP,
                 "tcp": api.SIPTransport.SIP_TRANSPORT_TCP, "tls": api.SIPTransport.SIP_TRANSPORT_TLS}[a.transport]
    trunk = api.SIPOutboundTrunkInfo(name=tname, address=a.address, numbers=[num], transport=transport,
                                     destination_country="AU", auth_username=a.user, auth_password=pw)
    existing = [t for t in (await lk.sip.list_outbound_trunk(api.ListSIPOutboundTrunkRequest())).items if t.name == tname]
    if a.dry_run:
        print(f"DRY RUN: would {'update ' + existing[0].sip_trunk_id if existing else 'create'} outbound trunk {tname} -> {a.address}")
    elif existing:
        await lk.sip.update_outbound_trunk(existing[0].sip_trunk_id, trunk)
        print(f"updated outbound trunk {existing[0].sip_trunk_id} ({tname})")
    else:
        t = await lk.sip.create_outbound_trunk(api.CreateSIPOutboundTrunkRequest(trunk=trunk))
        print(f"created outbound trunk {t.sip_trunk_id} ({tname})")
    print("Use this trunk id as the outbound trunk for the warm transfer; caller id on the leg = " + num)


async def cmd_delete(lk, a) -> None:
    from livekit import api
    if a.trunk:
        await lk.sip.delete_trunk(api.DeleteSIPTrunkRequest(sip_trunk_id=a.trunk)); print("deleted trunk", a.trunk)
    if a.rule:
        await lk.sip.delete_dispatch_rule(api.DeleteSIPDispatchRuleRequest(sip_dispatch_rule_id=a.rule)); print("deleted rule", a.rule)
    if not (a.trunk or a.rule):
        sys.exit("give --trunk ST_... or --rule SDR_...")


def _duration(seconds: int):
    from google.protobuf.duration_pb2 import Duration
    return Duration(seconds=seconds) if seconds else None


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="list trunks and dispatch rules")
    i = sub.add_parser("inbound", help="create/update the inbound trunk + dispatch rule for a number")
    i.add_argument("--number", required=True, help="the number we own, e.g. +61399999999 or 03 9999 9999")
    i.add_argument("--user"); i.add_argument("--password")
    i.add_argument("--no-auth", action="store_true", help="no password (for a carrier URI route that sends none); caps: ring timeout and max call length still apply")
    i.add_argument("--allow-ip", action="append", help="allowed source IP/CIDR (LiveKit must enable allowed_addresses for the project)")
    i.add_argument("--ring-timeout", type=int, default=10, help="seconds a caller rings with no agent before LiveKit rejects (486), so the carrier can fail over; default 10")
    i.add_argument("--max-call", type=int, default=1800, help="max call length in seconds, default 1800 (a runaway call can't run for hours)")
    i.add_argument("--agent-name", default="", help="only if the phone worker is named; default: unnamed worker, automatic dispatch")
    i.add_argument("--dry-run", action="store_true")
    o = sub.add_parser("outbound", help="create/update an outbound trunk for the warm transfer")
    o.add_argument("--address", required=True, help="carrier SIP host")
    o.add_argument("--user", required=True); o.add_argument("--password")
    o.add_argument("--number", required=True, help="caller id for outbound legs (a number we own)")
    o.add_argument("--transport", choices=["auto", "udp", "tcp", "tls"], default="auto")
    o.add_argument("--dry-run", action="store_true")
    d = sub.add_parser("delete", help="delete a trunk or rule by id")
    d.add_argument("--trunk"); d.add_argument("--rule")
    a = p.parse_args()
    load_env()
    from livekit import api

    async def run():
        lk = api.LiveKitAPI()
        try:
            await {"status": cmd_status, "inbound": cmd_inbound, "outbound": cmd_outbound, "delete": cmd_delete}[a.cmd](lk, a)
        finally:
            await lk.aclose()
    try:
        asyncio.run(run())
    except api.twirp_client.TwirpError as e:
        sys.exit(f"LiveKit error: {e.code} {e.message}")   # never includes the request body, so no secrets


if __name__ == "__main__":
    main()
