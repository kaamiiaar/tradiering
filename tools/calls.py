"""Render calls/ into one static, phone-friendly page: out/calls.html (newest first).

  .venv/bin/python tools/calls.py
Customer data: out/calls.html is gitignored like calls/.
"""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # this script lives in tools/; work from the repo root
sys.path.insert(0, ROOT); os.chdir(ROOT)
import datetime, glob, html, json, os
import businesses

OUTCOMES = {"job_taken": "Job taken", "emergency_transfer_requested": "Emergency, owner called",
            "no_job_taken": "No job taken"}

CSS = """
:root{--bg:#f6f5f2;--card:#fff;--ink:#1d2330;--mute:#6b7280;--line:#e5e2db;--accent:#1f5f4a;--warn:#a4381f}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:640px;margin:0 auto;padding:20px 16px 48px}
h1{font-size:22px;margin:8px 0 2px}
.sub{color:var(--mute);margin:0 0 18px;font-size:14px}
.call{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin:0 0 12px}
.top{display:flex;justify-content:space-between;gap:8px;align-items:baseline}
.when{font-weight:600}
.who{color:var(--mute);font-size:14px}
.badge{display:inline-block;font-size:12px;font-weight:600;padding:2px 9px;border-radius:99px;background:#e8f1ed;color:var(--accent);white-space:nowrap}
.badge.emergency{background:#fbe9e4;color:var(--warn)}
.badge.none{background:#eeedea;color:var(--mute)}
.summary{margin:8px 0 6px;white-space:pre-line}
.meta{color:var(--mute);font-size:13px}
details{margin-top:8px}
summary{cursor:pointer;color:var(--accent);font-weight:600;font-size:14px;padding:8px 0;min-height:44px;display:flex;align-items:center}
.t{margin:0 0 8px;font-size:14px}
.t b{display:inline-block;min-width:92px;color:var(--mute);font-weight:600}
.empty{color:var(--mute);text-align:center;padding:40px 0}
"""


def load_calls() -> list[dict]:
    out = []
    for p in glob.glob(os.path.join(ROOT, "calls", "*", "*.json")):
        try:
            out.append(json.load(open(p)))
        except ValueError:
            pass
    return sorted(out, key=lambda r: r["started_at"], reverse=True)


def card(r: dict) -> str:
    e = html.escape
    try:
        b = businesses.load_business(r["business"])
    except OSError:
        b = {"name": r["business"], "hours": {}}
    start = datetime.datetime.fromisoformat(r["started_at"]).astimezone(businesses.ZoneInfo("Australia/Melbourne"))
    when = start.strftime("%a %-d %b, %-I:%M %p").replace("AM", "am").replace("PM", "pm")
    caller = r.get("caller_number") or "web call"
    job = r.get("job")
    label = OUTCOMES.get(r["outcome"], r["outcome"])
    cls = " emergency" if r["outcome"] == "emergency_transfer_requested" else " none" if r["outcome"] == "no_job_taken" else ""
    lines = f'<p class="summary">{e(r.get("summary", ""))}</p>'
    if job:
        lines += f'<div class="meta">Call back {e(job["callback_number"])} ({e(job["callback_time"])})</div>'
    turns = "".join(f'<p class="t"><b>{"Caller" if t["role"] == "caller" else "Receptionist"}</b>{e(t["text"])}</p>'
                    for t in r["transcript"])
    mins, secs = divmod(int(r["duration_s"]), 60)
    return (f'<article class="call"><div class="top"><span class="when">{e(when)}</span>'
            f'<span class="badge{cls}">{e(label)}</span></div>'
            f'<div class="who">{e(caller)} &middot; {e(b["name"])} &middot; {mins}m {secs:02d}s</div>{lines}'
            f'<details><summary>Transcript</summary>{turns}</details></article>')


def render() -> str:
    calls = load_calls()
    body = "".join(card(r) for r in calls) or '<p class="empty">No calls yet.</p>'
    return (f'<!doctype html><html lang="en-AU"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>Calls</title>'
            f'<style>{CSS}</style></head><body><main><h1>Calls</h1>'
            f'<p class="sub">{len(calls)} call{"s" if len(calls) != 1 else ""}, newest first</p>{body}</main></body></html>')


if __name__ == "__main__":
    os.makedirs(os.path.join(ROOT, "out"), exist_ok=True)
    path = os.path.join(ROOT, "out", "calls.html")
    open(path, "w").write(render())
    print("wrote", path)
