"""Jessa Lab page and API (see sim.py). Local by default: http://127.0.0.1:8098/

    .venv/bin/python lab/server.py            # LAB_HOST (default 127.0.0.1), LAB_PORT (default 8098)

GET  /                  the page (lab/ui/index.html)
GET  /api/calls         every simulated call, newest first, with its feedback
POST /api/feedback      {id, verdict: good|work|bad|"", note, lines: {"<turn index>": {"better", "why", "tags": [...]}}}
POST /api/generate      {n, trade, twist}: runs sim.py in the background (one batch at a time)
GET  /api/status        {running, log} of the latest batch
Feedback: lab/data/feedback/<id>.json (latest) and lab/data/feedback.jsonl (every save, for later use in the example bank).
"""
import json, os, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LAB = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(LAB)
DATA = os.path.join(LAB, "data")
CALLS = os.path.join(DATA, "calls")
FB = os.path.join(DATA, "feedback")
LOG = os.path.join(DATA, "batch.log")
sys.path.insert(0, LAB)
from sim import TWISTS  # noqa: E402

TRADES = ["plumber", "electrician", "carpenter", "builder", "painter", "tiler", "flooring", "landscaper", "roofer", "handyman"]
_batch: dict = {"proc": None, "started": 0.0, "n": 0}
_lock = threading.Lock()


def _read(p):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def calls() -> list[dict]:
    out = []
    for name in sorted(os.listdir(CALLS) if os.path.isdir(CALLS) else [], reverse=True):
        if name.endswith(".json"):
            c = _read(os.path.join(CALLS, name))
            if c:
                c["feedback"] = _read(os.path.join(FB, name)) or {}
                c["judges"] = judges_for(c["id"])
                out.append(c)
    return out


def save_feedback(d: dict) -> dict:
    cid = str(d.get("id", ""))
    if not cid or "/" in cid or not os.path.exists(os.path.join(CALLS, cid + ".json")):
        raise ValueError("unknown call")
    verdict = d.get("verdict") if d.get("verdict") in ("good", "work", "bad") else ""
    lines = {}
    for k, v in (d.get("lines") or {}).items():
        if str(k).isdigit() and isinstance(v, dict):
            better, why = str(v.get("better", ""))[:1000].strip(), str(v.get("why", ""))[:1000].strip()
            if better or why:
                lines[str(k)] = {"better": better, "why": why}
            tags = [str(t)[:40] for t in (v.get("tags") or []) if isinstance(t, str)][:8] if isinstance(v, dict) else []
            if tags and str(k).isdigit():
                lines.setdefault(str(k), {"better": "", "why": ""})["tags"] = tags
            jv = {str(l)[:2]: x for l, x in (v.get("judges") or {}).items() if x in ("agree", "disagree")} if isinstance(v.get("judges"), dict) else {}
            if jv and str(k).isdigit():
                lines.setdefault(str(k), {"better": "", "why": ""})["judges"] = jv
    jcall = {str(l)[:2]: x for l, x in (d.get("judges") or {}).items() if x in ("agree", "disagree")} if isinstance(d.get("judges"), dict) else {}
    fb = {"id": cid, "verdict": verdict, "note": str(d.get("note", ""))[:4000].strip(), "lines": lines, "judges": jcall,
          "saved": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    os.makedirs(FB, exist_ok=True)
    tmp = os.path.join(FB, cid + ".json.part")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(fb, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(FB, cid + ".json"))
    with open(os.path.join(DATA, "feedback.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(fb, ensure_ascii=False) + "\n")
    return fb


JUDGES_DIR = os.path.join(DATA, "judges")


def judge_letters() -> dict:
    """judge name -> letter (A, B, ...), fixed once in a shuffled order, so the reviewer compares them blind."""
    import random
    p = os.path.join(JUDGES_DIR, "letters.json")
    names = sorted(d for d in (os.listdir(JUDGES_DIR) if os.path.isdir(JUDGES_DIR) else []) if os.path.isdir(os.path.join(JUDGES_DIR, d)))
    cur = _read(p) or {}
    new = [n for n in names if n not in cur]
    if new:
        random.shuffle(new)
        used = set(cur.values())
        free = [chr(65 + i) for i in range(26) if chr(65 + i) not in used]
        for n, l in zip(new, free):
            cur[n] = l
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cur, f)
    return cur


def judges_for(cid: str) -> dict:
    """{letter: judge result} for one call."""
    out = {}
    for name, letter in judge_letters().items():
        r = _read(os.path.join(JUDGES_DIR, name, cid + ".json"))
        if r:
            r = {k: v for k, v in r.items() if k not in ("judge", "model")}
            out[letter] = r
    return dict(sorted(out.items()))


def judge_board() -> list[dict]:
    """Per judge: how often the reviewer agreed, cost, speed. Names revealed only once he has voted 30 times in total."""
    letters = judge_letters()
    votes = {l: {"agree": 0, "disagree": 0} for l in letters.values()}
    total = 0
    for name in os.listdir(FB) if os.path.isdir(FB) else []:
        fb = _read(os.path.join(FB, name)) or {}
        for line in (fb.get("lines") or {}).values():
            for l, v in (line.get("judges") or {}).items():
                if l in votes and v in ("agree", "disagree"):
                    votes[l][v] += 1
                    total += 1
        for l, v in (fb.get("judges") or {}).items():
            if l in votes and v in ("agree", "disagree"):
                votes[l][v] += 1
                total += 1
    board = []
    for name, l in letters.items():
        rs = [_read(os.path.join(JUDGES_DIR, name, f)) for f in os.listdir(os.path.join(JUDGES_DIR, name)) if f.endswith(".json")]
        rs = [r for r in rs if r]
        v = votes[l]
        n = v["agree"] + v["disagree"]
        board.append({"letter": l, "name": name if total >= 30 else "", "agree": v["agree"], "disagree": v["disagree"],
                      "rate": round(100 * v["agree"] / n) if n else None, "calls": len(rs),
                      "cost_per_call": round(sum(r.get("cost", 0) for r in rs) / len(rs), 4) if rs else None,
                      "seconds": round(sum(r.get("seconds", 0) for r in rs) / len(rs), 1) if rs else None})
    return sorted(board, key=lambda b: b["letter"])


CORPUS = os.environ.get("LAB_CORPUS", "")
VOTES = os.path.join(DATA, "corpus_votes.json")
SECTIONS = {"A": "Tradies on the phone", "B": "Customers", "C": "Phone manner and slang"}


def corpus() -> list[dict]:
    """The snippets (A1., B12. ...) from the corpus file, with the reviewer's keep / drop."""
    import re as _re
    votes = _read(VOTES) or {}
    out = []
    try:
        text = open(CORPUS, encoding="utf-8").read()
    except OSError:
        return out
    for m in _re.finditer(r"^([ABC]\d+)\. (.+?)(?=^\s*[ABC]\d+\. |^#|\Z)", text, _re.M | _re.S):
        sid, body = m.group(1), " ".join(m.group(2).split())
        q = _re.match(r'(".*?"(?:\s*\(.*?\))?)\s*[—-]\s*(.*)', body)
        quote, meta = (q.group(1), q.group(2)) if q else (body, "")
        link = _re.search(r"https?://\S+", meta)
        out.append({"id": sid, "section": SECTIONS[sid[0]], "quote": quote, "meta": _re.sub(r"https?://\S+", "", meta).strip(" .,"),
                    "link": link.group(0) if link else "", "unsure": "[?]" in body, "us": "[US]" in body, "vote": votes.get(sid, "")})
    return out


def vote(d: dict) -> dict:
    votes = _read(VOTES) or {}
    sid, v = str(d.get("id", ""))[:6], d.get("vote", "")
    if v in ("keep", "drop"):
        votes[sid] = v
    else:
        votes.pop(sid, None)
    os.makedirs(DATA, exist_ok=True)
    with open(VOTES, "w", encoding="utf-8") as f:
        json.dump(votes, f, indent=1)
    return {"ok": True}


def running() -> bool:
    p = _batch["proc"]
    return p is not None and p.poll() is None


def generate(d: dict) -> dict:
    with _lock:
        if running():
            return {"ok": False, "error": "A batch is already running."}
        n = max(1, min(20, int(d.get("n") or 6)))
        args = [os.path.join(ROOT, ".venv/bin/python"), os.path.join(LAB, "sim.py"), "--n", str(n)]
        if d.get("trade") in TRADES:
            args += ["--trade", d["trade"]]
        if d.get("twist"):
            args += ["--twist", str(d["twist"])[:200]]
        os.makedirs(DATA, exist_ok=True)
        log = open(LOG, "w", encoding="utf-8")
        _batch.update(proc=subprocess.Popen(args, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT), started=time.time(), n=n)
        return {"ok": True, "n": n}


def status() -> dict:
    try:
        lines = open(LOG, encoding="utf-8").read().splitlines()
    except OSError:
        lines = []
    keep = [l for l in lines if l.startswith(("making", "got", "  done", "  failed", "finished", "Traceback")) or "Error" in l]
    return {"running": running(), "n": _batch["n"], "since": int(time.time() - _batch["started"]) if _batch["started"] else 0,
            "log": keep[-30:]}


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "json" in ctype or "html" in ctype else ""))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._send(200, open(os.path.join(LAB, "ui", "index.html"), "rb").read(), "text/html")
        if path == "/api/calls":
            return self._send(200, {"calls": calls()})
        if path == "/api/corpus":
            return self._send(200, {"items": corpus()})
        if path == "/api/judges":
            return self._send(200, {"board": judge_board()})
        if path == "/api/status":
            return self._send(200, status())
        if path == "/api/meta":
            return self._send(200, {"trades": TRADES, "twists": TWISTS})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            d = json.loads(self.rfile.read(min(n, 200_000)) or b"{}")
            if self.path == "/api/feedback":
                return self._send(200, save_feedback(d))
            if self.path == "/api/corpus":
                return self._send(200, vote(d))
            if self.path == "/api/generate":
                return self._send(200, generate(d))
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        self._send(404, {"error": "not found"})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    host = os.environ.get("LAB_HOST", "127.0.0.1")
    port = int(os.environ.get("LAB_PORT", "8098"))
    print(f"Jessa Lab on http://{host}:{port}/", flush=True)
    ThreadingHTTPServer((host, port), H).serve_forever()
