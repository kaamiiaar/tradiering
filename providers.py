"""Which models hear (speech-to-text) and think (the text model) for Jessa, chosen by env. Used by agent.py.

JESSA_BRAIN=legacy (the default) | new: one switch for the whole setup (brain_defaults below); the settings here
still override it one by one. Defaults are exactly the LiveKit Inference setup of 2026-11-24 (Deepgram nova-3 en-AU,
openai/gpt-4.1-mini), so an unset env changes nothing. Direct provider calls (our own keys, no LiveKit Inference in between),:

  LLM_PROVIDER     livekit (default) | openrouter | gemini
  LLM_MODEL        the primary's model; default per provider (DEFAULT_LLM_MODELS). "google-direct:<model>" still works.
  LLM_FALLBACK     comma list of provider:model (or provider) tried on the same turn when the one before fails before
                   its first text or tool call. Default: none for livekit (today's behaviour), else
                   "gemini:gemini-3.5-flash-lite,livekit:openai/gpt-4.1-mini". Entries without their key are skipped.
  LLM_FIRST_TOKEN_S  4 (1.5 with JESSA_BRAIN=new, pinned to a fast host): a model with no text or tool call by then hands the turn to the next one.
  LLM_DOWN_S       300: a refused key, used-up credit or quota skips that provider this long.
  LLM_HEDGE_HOSTS  "" (off, the default) | comma list of OpenRouter hosts, e.g. "coreweave/fp8,google-vertex/global"
                   (the two steadiest after Parasail in a bench of 2026-11-26): a hedged request
                   (2026-11-26: "if deepseek fails we should have next availability zone of deepseek provider
                   ... instead of going to gemini"). The turn goes to the primary's hosts as usual; if no first text or
                   tool call by LLM_HEDGE_S, the same request also goes to the next hedge host, and whichever speaks
                   first is used (the other is cancelled before it says anything). Only when all of them miss
                   LLM_FIRST_TOKEN_S (counted from the first request) does the turn go to the next model. An error from
                   one host starts the next one at once. Same routing rules (zdr, no data collection, the ignore list).
  LLM_HEDGE_S      0.8: when the next hedge host is asked (each one LLM_HEDGE_S after the one before).
  LLM_TEMPERATURE  0.2 for direct providers (LiveKit Inference keeps its default).
  LLM_PROMPT_PROFILE  per-family prompt add-ons (model_prompts/<family>.md); override with one profile for all
                   ("none") or family=profile pairs ("deepseek=none,gemini=gemini").
  OPENROUTER_IGNORE / _DATA_COLLECTION / _ZDR / _ONLY / _ORDER / _SORT / _FALLBACKS / _PROVIDER (JSON, replaces the rest):
                   OpenRouter host routing; by default no DeepSeek-run or other Chinese-cloud hosts, no prompt
                   storage, zero-data-retention hosts only. JESSA_BRAIN=new pins the order to the fast hosts
                   (OPENROUTER_ORDER=parasail,together,nebius, OPENROUTER_FALLBACKS=off: no other host), so every turn
                   of a call lands on the same host and its prompt cache (2026-11-26).
  JOB_SAVE         tool | after (default with JESSA_BRAIN=new and an OpenRouter key): "after" drops the save_job tool and
                   reads the job from the transcript once the call ends (jobextract.py, JOB_EXTRACT_TIMEOUT_S 10).
  LLM_REASONING    "" (the model's default) | off | minimal | low | medium | high: OpenRouter's reasoning setting.
  LLM_STOP         comma list of stop sequences, "\\n" for a newline. Default with LLM_REASONING=off: "\\nQ:,\\nA:,\\n→", so
                   she can't carry on into an example call's next line.

  STT_PROVIDER     livekit (default again, 2026-11-26: "then let's do exactly that";
                   LiveKit Inference, STT_MODEL, default deepgram/nova-3 en-AU with the business's keyterms; its final
                   words arrive about 0.35 s after speech ends, Scribe's 0.82 s from the US) | elevenlabs (Scribe direct,
                   ELEVENLABS_API_KEY, STT_ELEVEN_MODEL default scribe_v3_live) | deepgram (direct, DEEPGRAM_API_KEY).
                   LiveKit Inference's free plan allows 5 STT streams, so 5 calls at once.
  STT_FALLBACK     comma list of the same names, default livekit. Chosen once, at call start (pick_stt): the first in
                   the chain whose quick check passes hears the whole call; a call never changes STT provider halfway. Entries without their key are skipped.
  STT_KEYTERMS     1 (default) | 0: the business's words as keyterms (stt_keyterms) to Scribe, nova-3 and Flux.
  STT_CHECK_S      2: how long the call-start check of ElevenLabs may take before the next in the chain is used.
  Scribe gets key terms from the business (its name, the owner's name, the trade and service words) so names and
  trade words come out right.
"""
from __future__ import annotations

import asyncio, json, logging, os, re, time
from dataclasses import dataclass, field, replace
from typing import Any

from livekit.agents import APIConnectionError, inference, llm
from livekit.agents.types import NOT_GIVEN, APIConnectOptions, NotGivenOr

log = logging.getLogger("receptionist.providers")

DEFAULT_LLM_MODELS = {"livekit": "openai/gpt-4.1-mini", "openrouter": "deepseek/deepseek-v4.1-flash-1017",
                      "gemini": "gemini-3.5-flash-lite"}
LLM_PROVIDERS = tuple(DEFAULT_LLM_MODELS)
DIRECT_FALLBACK_DEFAULT = "gemini:gemini-3.5-flash-lite,livekit:openai/gpt-4.1-mini"
# OpenRouter hosts never used: the model makers' own APIs and Chinese clouds, so call text stays off them.
OPENROUTER_IGNORE_DEFAULT = ("deepseek,alibaba,baidu,siliconflow,stepfun,streamlake,antdigital,novita,moonshotai,z-ai,"
                             "minimax,tencent,bytedance")
PROMPT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "model_prompts")
# Google's documented placeholder for a function call Gemini 3 didn't write itself (no thought signature of its own).
GEMINI_SKIP_SIGNATURE = b"skip_thought_signature_validator"


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


# ------------------------------------------------------------------ JESSA_BRAIN: one switch for the whole setup
BRAINS = ("legacy", "new")


def brain() -> str:
    b = _env("JESSA_BRAIN", "legacy").lower()
    return b if b in BRAINS else "legacy"


def brain_defaults(name: str | None = None) -> dict:
    """The env defaults a brain stands for. legacy (the default): nothing, so everything is exactly the live version
    of 2026-11-24 (LiveKit Inference gpt-4.1-mini, examples.md, no Teach Jessa rules in
    the prompt). new: direct models with the fallback chain (DeepSeek V4.1 Flash on OpenRouter when OPENROUTER_API_KEY
    is set, pinned to the fast hosts with thinking off (FAST_HOST), else Gemini 3.5 Flash Lite; low temperature), the example bank and the tradie's own rules word for word as PRIORITY
    RULES above the examples (TEACH_RULES; 2026-11-25)."""
    if (name or brain()) != "new":
        return {}
    if not os.environ.get("OPENROUTER_API_KEY"):
        return {"LLM_PROVIDER": "gemini", "LLM_TEMPERATURE": "0.2", "EXAMPLES": "bank", "TEACH_RULES": "on"}
    return {"LLM_PROVIDER": "openrouter", "LLM_TEMPERATURE": "0.2", "EXAMPLES": "bank", "TEACH_RULES": "on", **FAST_HOST}


# The fast DeepSeek hosts, in order (2026-11-26: "lock it to fast server then.. keeps cache warm too"). Bench of
# 2026-11-25: Parasail first token p50 0.71 s, Together 0.87, Nebius 0.89; OpenRouter's default routing p50 2.06, p90 6.23,
# a different host per call. No fallback to other hosts: when all three fail the turn goes to the next model (Gemini).
# With one host the first-token limit can be tight, so a stalled request hands over quickly. Thinking off (with the stop
# sequences, stop_sequences): text calls 2026-11-26, 30 each, first token median 0.41 s against 1.08 s on main, same or better
# accuracy; with thinking on, Parasail took 1.0 to 1.5 s and the save turn often passed the 1.5 s limit.
FAST_HOST = {"OPENROUTER_ORDER": "parasail,together,nebius", "OPENROUTER_FALLBACKS": "off", "LLM_FIRST_TOKEN_S": "1.5",
             "LLM_REASONING": "off"}


def job_save() -> str:
    """JOB_SAVE: how the job gets saved. "after" (default with JESSA_BRAIN=new; 2026-11-26): no save_job tool during
    the call; jobextract.py fills the job from the transcript once the call has ended, so she never waits on a tool round.
    "tool" (default with legacy): the save_job tool, as before. "after" needs OPENROUTER_API_KEY (the extraction runs on the
    same pinned DeepSeek); without it the tool stays."""
    v = _env("JOB_SAVE").lower()
    if v not in ("tool", "after"):
        v = "after" if brain() == "new" else "tool"
    if v == "after" and not os.environ.get("OPENROUTER_API_KEY"):
        return "tool"
    return v


def apply_brain() -> dict:
    """Fill in the brain's defaults; any env already set (an individual setting) wins. Returns what was filled in."""
    filled = {}
    for k, v in brain_defaults().items():
        if not os.environ.get(k, "").strip():
            os.environ[k] = filled[k] = v
    return filled


# ------------------------------------------------------------------ choosing the text model
def parse_spec(spec: str) -> tuple[str, str]:
    """'openrouter:deepseek/x' -> ('openrouter', 'deepseek/x'); 'gemini' -> ('gemini', its default);
    'google-direct:gemini-x' -> ('gemini', 'gemini-x'); anything else is a LiveKit Inference model id."""
    spec = (spec or "").strip()
    head, sep, rest = spec.partition(":")
    head = head.strip().lower()
    if head == "google-direct":
        return "gemini", rest.strip() or DEFAULT_LLM_MODELS["gemini"]
    if head in LLM_PROVIDERS:
        return head, rest.strip() or DEFAULT_LLM_MODELS[head]
    return "livekit", spec or DEFAULT_LLM_MODELS["livekit"]


def llm_primary() -> tuple[str, str]:
    provider = _env("LLM_PROVIDER", "livekit").lower()
    model = _env("LLM_MODEL")
    if provider not in LLM_PROVIDERS:
        log.warning("unknown LLM_PROVIDER %r: using livekit", provider)
        provider = "livekit"
    if model.startswith("google-direct:") or (model and ":" in model and model.split(":", 1)[0] in LLM_PROVIDERS):
        return parse_spec(model)
    return provider, model or DEFAULT_LLM_MODELS[provider]


def key_ready(provider: str) -> bool:
    if provider == "openrouter":
        return bool(os.environ.get("OPENROUTER_API_KEY"))
    if provider == "gemini":
        return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    if provider == "livekit":
        return bool(os.environ.get("LIVEKIT_API_KEY") and os.environ.get("LIVEKIT_API_SECRET"))
    return False


def llm_chain(primary: tuple[str, str] | None = None, fallback: str | None = None) -> list[tuple[str, str]]:
    """The primary model, then the fallbacks: each provider:model once, fallbacks without their key left out."""
    primary = primary or llm_primary()
    if fallback is None:
        fallback = os.environ.get("LLM_FALLBACK")
        if fallback is None:
            fallback = "" if primary[0] == "livekit" else DIRECT_FALLBACK_DEFAULT
    chain = [primary]
    for entry in fallback.split(","):
        if not entry.strip():
            continue
        item = parse_spec(entry)
        if item not in chain and key_ready(item[0]):
            chain.append(item)
    return chain


def llm_label(chain: list[tuple[str, str]] | None = None) -> str:
    """'openrouter:deepseek/... > gemini:gemini-3.5-flash-lite' for logs and call records."""
    chain = chain or llm_chain()
    return " > ".join(f"{p}:{m}" for p, m in chain)


def openrouter_provider() -> dict:
    """OpenRouter's request "provider" object (host routing), from env."""
    raw = _env("OPENROUTER_PROVIDER")
    if raw:
        try:
            value = json.loads(raw)
            if isinstance(value, dict):
                return value
        except ValueError:
            log.warning("OPENROUTER_PROVIDER is not a JSON object: ignored")

    def names(var, default=""):
        return [n.strip() for n in os.environ.get(var, default).split(",") if n.strip()]
    out: dict = {}
    data = os.environ.get("OPENROUTER_DATA_COLLECTION", "deny").strip().lower()
    if data in ("allow", "deny"):
        out["data_collection"] = data
    if os.environ.get("OPENROUTER_ZDR", "1").strip().lower() in ("1", "true", "on", "yes"):
        out["zdr"] = True
    if only := names("OPENROUTER_ONLY"):
        out["only"] = only
    if ignore := names("OPENROUTER_IGNORE", OPENROUTER_IGNORE_DEFAULT):
        out["ignore"] = ignore
    if order := names("OPENROUTER_ORDER"):
        out["order"] = order
        if os.environ.get("OPENROUTER_FALLBACKS", "on").strip().lower() in ("0", "off", "false", "no"):
            out["allow_fallbacks"] = False
    if sort := _env("OPENROUTER_SORT").lower():
        out["sort"] = sort
    return out


def reasoning() -> str:
    v = _env("LLM_REASONING").lower()
    return v if v in ("off", "none", "minimal", "low", "medium", "high") else ""


def stop_sequences() -> list[str]:
    """LLM_STOP, else "\\nQ:" and "\\nA:" when reasoning is off (with thinking off DeepSeek sometimes carries on in the
    example format and writes the caller's next line, or, once, a tool call as text, "→ end_call {}"; with thinking on a stop could
    cut its thinking, so none)."""
    raw = os.environ.get("LLM_STOP")
    if raw is None:
        return ["\nQ:", "\nA:", "\n→"] if reasoning() in ("off", "none") else []
    return [x.replace("\\n", "\n") for x in raw.split(",") if x.strip()]


def openrouter_body(hosts: list[str] | None = None) -> dict:
    """The OpenRouter-only part of each request: host routing, reasoning and stop sequences. hosts: just these hosts,
    in order, no others (a hedge host), with the same data rules."""
    body: dict = {"provider": openrouter_provider()}
    if hosts:
        body["provider"] = {**{k: v for k, v in body["provider"].items() if k not in ("only", "sort")},
                            "order": list(hosts), "allow_fallbacks": False}
    r = reasoning()
    if r:
        body["reasoning"] = {"enabled": False} if r in ("off", "none") else {"effort": r}
    if stops := stop_sequences():
        body["stop"] = stops
    return body


def make_one(provider: str, model: str, *, client: Any = None, hosts: list[str] | None = None) -> llm.LLM:
    """One LiveKit LLM for provider:model. client: an openai.AsyncClient (tests, or a hedge sharing the primary's
    connections). hosts: OpenRouter only, pinned to these hosts (openrouter_body)."""
    temperature = _float("LLM_TEMPERATURE", 0.2)
    if provider == "openrouter":
        from livekit.plugins import openai     # LLM.with_openrouter, plus reasoning and stop in the request body
        return openai.LLM(model=model, base_url="https://openrouter.ai/api/v1", temperature=temperature,
                          api_key=os.environ.get("OPENROUTER_API_KEY") or ("test" if client else None),
                          client=client, extra_body=openrouter_body(hosts))
    if provider == "gemini":
        from livekit.plugins import google
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        return google.LLM(model=model, api_key=key, temperature=temperature)   # Gemini 3 flash: thinking "minimal" by default
    return inference.LLM(model)


# ------------------------------------------------------------------ per-family prompt add-ons
def model_family(provider: str, model: str) -> str:
    """deepseek, gemini or openai, from the model's name first (OpenRouter serves every family), else the provider."""
    name = (model or "").lower()
    if "deepseek" in name:
        return "deepseek"
    if "claude" in name or name.startswith("anthropic/"):
        return "anthropic"
    if "gemini" in name or "gemma" in name or name.startswith("google/"):
        return "gemini"
    return "gemini" if provider == "gemini" else "openai"


_profile_texts: dict[str, str] = {}


def prompt_profile(provider: str, model: str) -> str:
    family = model_family(provider, model)
    override = _env("LLM_PROMPT_PROFILE").lower()
    if not override:
        return family
    if "=" not in override:
        return override
    pairs = dict(p.strip().split("=", 1) for p in override.split(",") if "=" in p)
    return pairs.get(family, family).strip()


def profile_text(profile: str) -> str:
    """The add-on for a profile ('' for none or a missing file), read once. Lines starting with # are notes."""
    if profile not in _profile_texts:
        text = ""
        if re.fullmatch(r"[a-z0-9_-]+", profile or "") and profile != "none":
            try:
                with open(os.path.join(PROMPT_DIR, profile + ".md"), encoding="utf-8") as f:
                    text = "\n".join(l for l in f.read().splitlines() if not l.startswith("#")).strip()
            except OSError:
                text = ""
        _profile_texts[profile] = text
    return _profile_texts[profile]


def with_profile(chat_ctx: llm.ChatContext, provider: str, model: str) -> llm.ChatContext:
    """The chat with the answering model's own add-on right after the system prompt (unchanged when it has none)."""
    text = profile_text(prompt_profile(provider, model))
    if not text:
        return chat_ctx
    ctx = chat_ctx.copy()
    at = next((i + 1 for i, it in enumerate(ctx.items)
               if getattr(it, "type", "") == "message" and it.role in ("system", "developer")), 0)
    ctx.items.insert(at, llm.ChatMessage(role="system", content=[text]))
    return ctx


# ------------------------------------------------------------------ the call-start line (prompt cache routing)
# OpenRouter keeps a conversation on one host by hashing its first system and first user message, and on Parasail that
# also decides which cached copy a request can reuse: a warm-up sent before the caller speaks only helped once the first
# user message was the same in the warm-up and in every real turn (measured 2026-11-26: turn 1 after a warm-up cached
# 0 of 6,242 tokens, with this line 4,096 of 6,256). So a phone call (one that starts with Jessa's opening line) gets
# this fixed line as its first user message, the same in every request of every call.
CALL_START = "(The phone rings and you pick up.)"


def with_call_start(chat_ctx: llm.ChatContext) -> llm.ChatContext:
    """The chat with CALL_START before the first assistant line, when the chat starts with one (unchanged otherwise)."""
    items = chat_ctx.items
    at = next((i for i, it in enumerate(items)
               if getattr(it, "type", "") == "message" and it.role not in ("system", "developer")), None)
    if at is None or items[at].role != "assistant":
        return chat_ctx
    ctx = chat_ctx.copy()
    ctx.items.insert(at, llm.ChatMessage(role="user", content=[CALL_START]))
    return ctx


# ------------------------------------------------------------------ the fallback chain
_FATAL_RE = re.compile(r"\b40[123]\b|quota|credit|billing|payment|insufficient|RESOURCE_EXHAUSTED|"
                       r"authentication|permission|invalid.{0,3}(x-)?api.?key|unauthori[sz]ed|not set",
                       re.IGNORECASE)
_down_until: dict[str, float] = {}


def is_down(provider: str) -> bool:
    return time.monotonic() < _down_until.get(provider, 0.0)


def mark_down(provider: str, reason: str) -> None:
    first = not is_down(provider)
    seconds = _float("LLM_DOWN_S", 300)
    _down_until[provider] = time.monotonic() + seconds
    if first:
        log.warning("llm_down %s for %.0fs: %s", provider, seconds, reason[:200])


def _has_output(chunk: llm.ChatChunk) -> bool:
    d = chunk.delta
    return bool(d and (d.content or d.tool_calls))


def hedge_hosts() -> list[str]:
    return [h.strip() for h in _env("LLM_HEDGE_HOSTS").split(",") if h.strip()]


@dataclass
class Link:
    provider: str
    model: str
    llm: llm.LLM
    hedges: list[tuple[str, llm.LLM]] = field(default_factory=list)   # (host, the same model pinned to that host)

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model}"


class ChainLLM(llm.LLM):
    """Tries each model in order on the same turn. A model that fails before its first text or tool call (error,
    refused key, quota, no first token in first_token_s) hands the turn to the next; once a reply has started a
    failure is final (no second, overlapping reply). Fatal errors (key, credit, quota) skip the provider for
    LLM_DOWN_S. The last model has no first-token limit (only the session's own timeout)."""

    def __init__(self, links: list[Link], *, first_token_s: float | None = None, hedge_s: float | None = None):
        if not links:
            raise ValueError("at least one model")
        super().__init__()
        self.links = links
        self.first_token_s = _float("LLM_FIRST_TOKEN_S", 4) if first_token_s is None else first_token_s
        self.hedge_s = _float("LLM_HEDGE_S", 0.8) if hedge_s is None else hedge_s
        self.last_answered: str = ""
        self.last_host: str = ""        # the hedge host that answered, "" when the link's own request did
        for m in self._all_llms():
            m.on("metrics_collected", self._forward_metrics)

    def _all_llms(self) -> list[llm.LLM]:
        return [m for link in self.links for m in [link.llm] + [h for _, h in link.hedges]]

    def _forward_metrics(self, *args, **kwargs):
        self.emit("metrics_collected", *args, **kwargs)

    @property
    def model(self) -> str:
        return self.links[0].model

    @property
    def provider(self) -> str:
        return self.links[0].provider

    @property
    def label(self) -> str:
        return " > ".join(l.name for l in self.links)

    def chat(self, *, chat_ctx: llm.ChatContext, tools: list | None = None,
             conn_options: APIConnectOptions = APIConnectOptions(max_retry=0),
             parallel_tool_calls: NotGivenOr[bool] = NOT_GIVEN, tool_choice: NotGivenOr[Any] = NOT_GIVEN,
             extra_kwargs: NotGivenOr[dict[str, Any]] = NOT_GIVEN) -> llm.LLMStream:
        return ChainStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options,
                           parallel_tool_calls=parallel_tool_calls, tool_choice=tool_choice, extra_kwargs=extra_kwargs)

    def prewarm(self, *, loop=None) -> None:
        self.links[0].llm.prewarm(loop=loop)

    async def warm(self, chat_ctx: llm.ChatContext, tools: list | None = None, timeout: float = 6.0) -> dict | None:
        """Warm the first model for this call (2026-11-26: "keeps cache warm too"): one request of one output
        token with this call's exact prefix (system prompt, the model's add-on, tools, opening line), sent while the
        greeting plays, so the connection is open and the host has the prefix cached before the caller's first words.
        Same HTTP client and routing as the real requests, but its own LLM object, so it adds no line to the call's
        metrics. Returns the usage ({"prompt", "cached"}) or None; never raises."""
        link = self.links[0]
        if link.provider != "openrouter" or is_down(link.provider) or not getattr(link.llm, "_client", None):
            return None
        try:
            from livekit.plugins import openai
            if getattr(self, "_warm_llm", None) is None:
                self._warm_llm = openai.LLM(model=link.model, base_url="https://openrouter.ai/api/v1",
                                            temperature=_float("LLM_TEMPERATURE", 0.2), client=link.llm._client,
                                            api_key="unused", extra_body=openrouter_body())
            ctx = with_profile(with_call_start(chat_ctx).copy(), link.provider, link.model)
            ctx.add_message(role="user", content=".")
            usage = None
            async with asyncio.timeout(timeout):
                async with self._warm_llm.chat(chat_ctx=ctx, tools=tools or [], extra_kwargs={"max_tokens": 1},
                                               conn_options=APIConnectOptions(max_retry=0, timeout=timeout)) as s:
                    async for ch in s:
                        if ch.usage:
                            usage = {"prompt": ch.usage.prompt_tokens, "cached": ch.usage.prompt_cached_tokens}
            log.info("llm_warm %s %s", link.name, usage)
            return usage
        except asyncio.CancelledError:
            raise
        except Exception as e:      # a warm-up never costs the call anything
            log.warning("llm_warm failed: %s: %s", type(e).__name__, str(e)[:160])
            return None

    async def aclose(self) -> None:
        for m in self._all_llms():
            m.off("metrics_collected", self._forward_metrics)
            await m.aclose()


def _gemini_signatures(link: Link, chat_ctx: llm.ChatContext) -> None:
    """Function calls another model wrote carry no Gemini thought signature, which Gemini 3 refuses: give them
    Google's placeholder (the plugin sends the signatures it keeps per call id)."""
    sigs = getattr(link.llm, "_thought_signatures", None)
    if sigs is None:
        return
    for it in chat_ctx.items:
        if getattr(it, "type", "") == "function_call" and it.call_id not in sigs:
            sigs[it.call_id] = GEMINI_SKIP_SIGNATURE


GEMINI_MIN_DEADLINE_S = 10.0   # Gemini refuses a request deadline under 10 s (400 INVALID_ARGUMENT)


def _link_options(link: Link, opts: APIConnectOptions) -> APIConnectOptions:
    """One try per model (the chain is the retry). The chain's first-token limit decides when to move on, so a
    provider's own timeout only has to be long enough for it to accept the request."""
    opts = replace(opts, max_retry=0)
    if link.provider == "gemini" and opts.timeout < GEMINI_MIN_DEADLINE_S:
        opts = replace(opts, timeout=GEMINI_MIN_DEADLINE_S)
    return opts


class ChainStream(llm.LLMStream):
    _llm_request_span_name = "llm_chain"
    _llm_attempt_span_name = None
    _genai_operation_name = None

    def __init__(self, chain: ChainLLM, *, chat_ctx, tools, conn_options, parallel_tool_calls, tool_choice,
                 extra_kwargs):
        super().__init__(chain, chat_ctx=chat_ctx, tools=tools, conn_options=conn_options)
        self._chain = chain
        self._parallel_tool_calls, self._tool_choice, self._extra_kwargs = parallel_tool_calls, tool_choice, extra_kwargs

    async def _metrics_monitor_task(self, event_aiter) -> None:
        async for _ in event_aiter:   # each model's own stream reports its metrics (forwarded by ChainLLM)
            pass

    async def _run(self) -> None:
        links = self._chain.links
        tries = [l for l in links if not is_down(l.provider)] or links[-1:]
        failures = []
        for n, link in enumerate(tries):
            last = n == len(tries) - 1
            ctx = with_profile(with_call_start(self._chat_ctx), link.provider, link.model)
            if link.provider == "gemini":
                _gemini_signatures(link, ctx)
            # The link's own request, then its hedge hosts (LLM_HEDGE_HOSTS): the same request to the same model on
            # another host, each started LLM_HEDGE_S after the one before while none has said anything yet.
            attempts = [(link.name, link.llm)] + [(f"{link.name}@{h}", m) for h, m in link.hedges]
            queue: asyncio.Queue = asyncio.Queue()
            tasks: list[asyncio.Task] = []
            t0 = time.monotonic()

            def start(i: int) -> None:
                model = attempts[i][1]

                async def produce():
                    try:
                        async with model.chat(chat_ctx=ctx, tools=self._tools, tool_choice=self._tool_choice,
                                              parallel_tool_calls=self._parallel_tool_calls,
                                              extra_kwargs=self._extra_kwargs,
                                              conn_options=_link_options(link, self._conn_options)) as stream:
                            async for chunk in stream:
                                await queue.put((i, "chunk", chunk))
                        await queue.put((i, "end", None))
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        await queue.put((i, "error", e))

                tasks.append(asyncio.create_task(produce()))
                if i:
                    log.info("llm_hedge %s asked after %.2f s", attempts[i][0], time.monotonic() - t0)

            start(0)
            held: dict[int, list[llm.ChatChunk]] = {}
            winner: int | None = None
            failed: list[str] = []
            gone: set[int] = set()          # attempts that failed before saying anything
            limit = t0 + self._chain.first_token_s
            try:
                while True:
                    timeout = None
                    next_hedge = t0 + self._chain.hedge_s * len(tasks) if len(tasks) < len(attempts) else None
                    if winner is None:
                        due = ([next_hedge] if next_hedge is not None else []) + ([] if last else [limit])
                        if due:
                            timeout = max(0.0, min(due) - time.monotonic())
                    try:
                        if timeout is None:
                            i, kind, item = await queue.get()
                        else:
                            i, kind, item = await asyncio.wait_for(queue.get(), timeout)
                    except asyncio.TimeoutError:
                        if next_hedge is not None and (last or next_hedge < limit) and time.monotonic() >= next_hedge - 0.001:
                            start(len(tasks))
                            continue
                        i, kind, item = None, "error", TimeoutError(f"no first token in {self._chain.first_token_s:g} s")
                    if winner is not None and i != winner:
                        continue        # a cancelled hedge's late chunk or error: never sent
                    if kind == "chunk":
                        if winner is None and not _has_output(item):
                            held.setdefault(i, []).append(item)     # usage before any words: kept until the reply starts
                            continue
                        if winner is None:
                            winner = self._won(link, attempts, i, tasks, n, failures, failed, t0)
                            for h in held.pop(i, []):
                                self._event_ch.send_nowait(h)
                        self._event_ch.send_nowait(item)
                        continue
                    if kind == "end":
                        if winner is None:      # an empty reply still counts as this model's
                            self._won(link, attempts, i, tasks, n, failures, failed, t0, spoke=False)
                        for h in held.pop(i, []):
                            self._event_ch.send_nowait(h)
                        return
                    e = item
                    who = attempts[i][0] if i is not None else link.name
                    reason = f"{who}: {type(e).__name__}: {str(e)[:160]}"
                    if winner is not None:
                        raise APIConnectionError(f"{reason} (after the reply started)", retryable=False) from e
                    fatal = bool(_FATAL_RE.search(f"{e} {getattr(e, 'status_code', '')}"))
                    if fatal:
                        mark_down(link.provider, reason)
                    if i is not None:
                        failed.append(reason)
                        gone.add(i)
                        if not fatal and len(gone) < len(tasks):
                            continue                # another host of this model is still working on it
                        if not fatal and len(tasks) < len(attempts) and (last or time.monotonic() < limit):
                            start(len(tasks))       # this host failed: ask the next one now, not at its time
                            continue
                        reason = "; ".join(failed)
                    elif failed:
                        reason = "; ".join(failed + [reason])
                    failures.append(reason)
                    if last:
                        raise APIConnectionError("all models failed: " + "; ".join(failures), retryable=False) from e
                    log.warning("llm_fallback %s -> %s", reason, tries[n + 1].name)
                    break
            finally:
                for t in tasks:
                    if not t.done():
                        t.cancel()
                for t in tasks:
                    try:
                        await t
                    except BaseException:
                        pass

    def _won(self, link: Link, attempts, i: int, tasks, n: int, failures, failed, t0: float, spoke: bool = True) -> int:
        """Attempt i answers this turn: the others are cancelled before they say anything; logs a fallback or hedge."""
        for j, t in enumerate(tasks):
            if j != i and not t.done():
                t.cancel()
        self._chain.last_answered = link.name
        self._chain.last_host = link.hedges[i - 1][0] if i else ""
        if spoke and n:
            log.warning("llm_fallback answered by %s after %s", link.name, "; ".join(failures))
        if len(tasks) > 1 or failed:
            log.warning("llm_hedge answered by %s after %.2f s (%d of %d hosts asked%s)",
                        attempts[i][0] if i else f"{link.name} (the first request)",
                        time.monotonic() - t0, len(tasks), len(attempts), "; " + "; ".join(failed) if failed else "")
        return i


def make_llm(spec: str | None = None, fallback: str | None = None) -> llm.LLM:
    """The session's text model. spec None: from env (LLM_PROVIDER, LLM_MODEL, LLM_FALLBACK). A bare LiveKit
    Inference model with no fallbacks is exactly inference.LLM(model), as before."""
    primary = parse_spec(spec) if spec else llm_primary()
    chain = llm_chain(primary, fallback if fallback is not None else (None if spec is None else ""))
    if len(chain) == 1 and chain[0][0] == "livekit":
        return inference.LLM(chain[0][1])
    links = [Link(p, m, make_one(p, m)) for p, m in chain]
    if links[0].provider == "openrouter" and (hosts := hedge_hosts()):
        first = links[0]      # the hedges share its HTTP client, so their connection to OpenRouter is already open
        first.hedges = [(h, make_one("openrouter", first.model, client=getattr(first.llm, "_client", None), hosts=[h]))
                        for h in hosts]
    return ChainLLM(links)


def smart_spec() -> str:
    """LLM_MODEL_SMART for the two-model router: default openai/gpt-4.1 on LiveKit Inference when the main model is
    LiveKit's, else none (the router stays off and every turn goes to the main chain)."""
    raw = _env("LLM_MODEL_SMART")
    if raw:
        return raw
    return "openai/gpt-4.1" if llm_primary()[0] == "livekit" else ""


# ------------------------------------------------------------------ speech-to-text
STT_PROVIDERS = ("livekit", "deepgram", "elevenlabs")


def stt_key_ready(provider: str) -> bool:
    if provider == "deepgram":
        return bool(os.environ.get("DEEPGRAM_API_KEY"))
    if provider == "elevenlabs":
        return bool(os.environ.get("ELEVENLABS_API_KEY") or os.environ.get("ELEVEN_API_KEY"))
    if provider == "livekit":
        return key_ready("livekit")
    return False


def stt_chain() -> list[str]:
    primary = _env("STT_PROVIDER", "livekit").lower()
    if primary not in STT_PROVIDERS:
        log.warning("unknown STT_PROVIDER %r: using livekit", primary)
        primary = "livekit"
    chain = [primary]
    for name in _env("STT_FALLBACK", "livekit").lower().split(","):
        name = name.strip()
        if name in STT_PROVIDERS and name not in chain and stt_key_ready(name):
            chain.append(name)
    if len(chain) > 1 and not stt_key_ready(primary):     # e.g. the Scribe default with no ElevenLabs key: straight to the next
        chain.pop(0)
    return chain


# Words callers use for each of the app's 10 trades (example_bank.TRADES), sent as keyterms so speech-to-text expects
# them: on real test calls 2026-11-25) nova-3 heard "flooring" as "flowing" twice and "hybrid flooring" as "high
# flowing". Most important first (a short list keeps the start). Short, distinctive words only; common words gain nothing.
TRADE_KEYTERMS: dict[str, list[str]] = {
    "plumber": ["plumber", "plumbing", "hot water system", "blocked drain", "burst pipe", "leaking tap", "toilet", "cistern",
                "gas fitting", "backflow", "Rheem", "Rinnai", "Dux", "Bosch", "instantaneous", "heat pump", "sewer", "downpipe",
                "stormwater", "water meter", "pressure relief valve", "mixer", "dishwasher", "gas leak", "CCTV drain camera",
                "relining", "water hammer"],
    "electrician": ["electrician", "sparky", "switchboard", "safety switch", "RCD", "tripping", "power point", "downlights",
                    "rewiring", "smoke alarm", "ceiling fan", "split system", "circuit breaker", "fuse", "LED", "oven",
                    "cooktop", "EV charger", "solar", "inverter", "data point", "TV antenna", "sparking", "burning smell",
                    "test and tag", "meter box"],
    "carpenter": ["carpenter", "carpentry", "decking", "merbau", "pergola", "skirting", "architraves", "door frame",
                  "joinery", "cladding", "weatherboard", "built-in wardrobe", "stud wall", "bearers and joists", "treated pine",
                  "hardwood", "sliding door", "door jamb", "stairs", "balustrade", "window frame", "fascia"],
    "builder": ["builder", "extension", "renovation", "double storey", "knockdown rebuild", "underpinning", "restumping",
                "plasterboard", "council permit", "building permit", "granny flat", "slab", "framing", "load-bearing wall",
                "second storey", "carport", "bathroom renovation", "kitchen renovation", "engineer", "site visit", "quote"],
    "painter": ["painter", "painting", "repaint", "weatherboards", "eaves", "render", "feature wall", "Dulux", "Taubmans",
                "undercoat", "primer", "ceilings", "skirting", "architraves", "fence", "roof painting", "lead paint", "two coats",
                "colour match", "low sheen", "semi gloss", "pressure wash"],
    "tiler": ["tiler", "tiling", "tiles", "retile", "regrout", "grout", "waterproofing", "splashback", "porcelain",
              "shower base", "screed", "mosaic", "subway tiles", "large format", "silicone", "leaking shower", "floor tiles",
              "wall tiles", "natural stone", "travertine", "bathroom", "laundry"],
    "flooring": ["flooring", "floor", "hybrid", "hybrid flooring", "laminate", "vinyl", "vinyl plank", "luxury vinyl plank",
                 "timber", "engineered timber", "carpet", "underlay", "skirting", "subfloor", "floorboards", "sanding",
                 "polishing", "tiles", "scotia", "levelling", "square metres", "measure and quote", "Godfrey Hirst", "Quick-Step",
                 "stairs", "rugs", "blinds"],
    "landscaper": ["landscaper", "landscaping", "retaining wall", "sleepers", "turf", "paving", "pavers", "garden beds",
                   "irrigation", "decking", "synthetic grass", "mulch", "drainage", "concreting", "exposed aggregate", "edging",
                   "planting", "tree removal", "stump grinding", "fencing", "pergola", "lawn"],
    "roofer": ["roofer", "roofing", "roof leak", "gutters", "box gutter", "Colorbond", "terracotta tiles", "re-pointing",
               "ridge capping", "roof restoration", "re-roof", "downpipes", "valley iron", "flashing", "skylight", "whirlybird",
               "gutter guard", "sarking", "concrete tiles", "corrugated iron", "storm damage", "leaking ceiling"],
    "handyman": ["handyman", "odd jobs", "flat pack", "fence repair", "gutter cleaning", "door hinge", "patching",
                 "shelving", "TV mounting", "curtain rails", "blinds", "plaster repair", "silicone", "door handle", "deck repair",
                 "pressure washing", "picture hanging", "rubbish removal", "lock"],
}
CALLER_WORDS = ["arvo"]      # real test calls 2026-11-26
KEYTERM_MAX = 100             # Scribe v3 Live: at most 100 terms and 1,000 characters (tested 2026-11-26)
KEYTERM_MAX_CHARS = 950       # under Scribe's 1,000
KEYTERM_SUBURBS = 10          # the business's own listed suburbs (Scribe)
# Deepgram (nova-3, Flux) takes keyterms up to about 500 tokens in all. A conservative count (deepgram_tokens) kept under
# DEEPGRAM_TOKENS leaves headroom for its tokeniser counting differently.
DEEPGRAM_TOKENS = 420
DEEPGRAM_SUBURBS = 55         # suburbs for Deepgram: the business's own, then nearby ones (or the list below for all-of-Melbourne)
# Melbourne suburbs for a business that covers all of Melbourne, most often said (and misheard) first: the inner city, then the
# big ones in each direction. On real test calls of 2026-11-26 nova-3 heard "Carlton" as "Carson".
MELBOURNE_SUBURBS = [
    "Carlton", "East Melbourne", "Richmond", "Fitzroy", "Collingwood", "Brunswick", "Coburg", "Preston", "Northcote",
    "Thornbury", "Reservoir", "Bundoora", "Heidelberg", "Ivanhoe", "Doncaster", "Templestowe", "Box Hill", "Balwyn", "Kew",
    "Hawthorn", "Camberwell", "Footscray", "Yarraville", "Williamstown", "Sunshine", "St Albans", "Werribee",
    "Hoppers Crossing", "Point Cook", "Tarneit", "Craigieburn", "Epping", "South Morang", "Mill Park", "Greensborough",
    "Essendon", "Moonee Ponds", "Pascoe Vale", "Glenroy", "Broadmeadows", "St Kilda", "Prahran", "South Yarra", "Brighton",
    "Elwood", "Caulfield", "Bentleigh", "Glen Waverley", "Mount Waverley", "Clayton", "Oakleigh", "Ringwood", "Croydon",
    "Dandenong", "Frankston", "Cranbourne", "Berwick", "Pakenham", "Narre Warren", "Southbank", "Docklands",
]


def deepgram_tokens(term: str) -> int:
    """A generous count of the tokens one keyterm takes: a token per 4 letters of each word (at least one), plus one."""
    return sum(max(1, -(-len(w) // 4)) for w in term.split()) + 1


def _suburbs(area: str, limit: int = KEYTERM_SUBURBS) -> list[str]:
    """'Bundoora, Heidelberg West and Reservoir' -> the suburb names; a description ("Melbourne's northern suburbs") gives none."""
    out = []
    for part in re.split(r",|;|/|:|\(|\)|\band\b|\n", area or ""):
        part = " ".join(part.split()).strip(" .")
        if part and len(part.split()) <= 3 and not re.search(r"suburbs?|'s\b|\bnorth(ern)?\b.*\bsouth|areas?\b|\bwide\b|"
                                                             r"^(north|south|east|west|inner|outer)(ern)?( city)?$|"
                                                             r"\bnearby\b|\bsurrounds?\b|\ball of\b|^the\b|^cbd$", part, re.I):
            out.append(part)
    return out[:limit]


def area_suburbs(business: dict, n: int = DEEPGRAM_SUBURBS) -> list[str]:
    """About n suburbs this business's callers are likely to say, most likely first: the ones it lists, then for an
    all-of-Melbourne business MELBOURNE_SUBURBS, else the 30 suburbs nearest the listed ones (suburbs.near), then
    MELBOURNE_SUBURBS to fill."""
    import form_prompt, suburbs
    area = business.get("area", "") if isinstance(business.get("area"), str) else ""
    own = _suburbs(area, 20)
    rest = [] if form_prompt.covers_all_melbourne(area) else suburbs.near(own, 30)
    out: list[str] = []
    for s in own + rest + MELBOURNE_SUBURBS:
        if s.lower() not in (x.lower() for x in out):
            out.append(s)
    return out[:n]


def stt_keyterms(business: dict | None, provider: str = "scribe") -> list[str]:
    """Words speech-to-text should expect on this tradie's calls, most important first: the business name, the owner's
    first name, the receptionist's name, the trade, their services and price-list items, the trade's words and the
    suburbs. provider "scribe" (the default): at most KEYTERM_MAX terms and KEYTERM_MAX_CHARS, with the suburbs the
    business lists. "deepgram": up to DEEPGRAM_TOKENS (deepgram_tokens), with about DEEPGRAM_SUBURBS suburbs."""
    if not business or business.get("unmatched"):
        return []
    import example_bank
    deepgram = provider == "deepgram"
    # this business's own words first (2026-11-26: "those keywords should be based on the user's use case itself"):
    # names, their services and price-list items as they wrote them, then their trade's words, then the suburbs they cover
    raw = [business.get("name", ""), (business.get("owner", "") or "").split(" ")[0], business.get("receptionist_name") or "Jessa",
           business.get("trade", "")]
    import services
    raw += CALLER_WORDS                    # words every caller says that nova-3 mishears ("this arvo" came out "this arrow", "this offer")
    raw += services.names(business)        # the structured list (services.py), or the old string split on commas
    raw += [p.get("item", "") for p in business.get("price_list") or [] if isinstance(p, dict)]
    raw += TRADE_KEYTERMS.get(example_bank.trade_of(business), [])
    raw += area_suburbs(business) if deepgram else _suburbs(business.get("area", "") if isinstance(business.get("area"), str) else "")
    terms: list[str] = []
    seen: set[str] = set()
    used = 0
    for t in raw:
        t = " ".join(str(t).split()).strip(" .")
        if not t or len(t) > 50 or len(t.split()) > 5 or t.lower() in seen or t.lower() in ("the business", "the team", "local"):
            continue
        if not deepgram and len(terms) >= KEYTERM_MAX:
            break
        cost = deepgram_tokens(t) if deepgram else len(t)
        if used + cost > (DEEPGRAM_TOKENS if deepgram else KEYTERM_MAX_CHARS):
            continue                  # too long for what's left: a shorter later term may still fit
        terms.append(t); seen.add(t.lower()); used += cost
    return terms


def make_one_stt(provider: str, keyterms: list[str] | None = None):
    if provider == "deepgram":
        from livekit.plugins import deepgram
        return deepgram.STT(model="nova-3", language="en-AU", api_key=os.environ.get("DEEPGRAM_API_KEY"),
                            keyterm=keyterms if keyterms else NOT_GIVEN)
    if provider == "elevenlabs":
        from livekit.plugins import elevenlabs
        # TURN_DETECTION=stt: Scribe commits on its own silence detection (SCRIBE_VAD_SILENCE_S), which then ends the
        # turn; otherwise manual commits, made when LiveKit's turn detector ends the turn.
        vad = ({"vad_silence_threshold_secs": _float("SCRIBE_VAD_SILENCE_S", 0.6)}
               if _env("TURN_DETECTION").lower() == "stt" else NOT_GIVEN)
        s = elevenlabs.STT(model="scribe_v2_realtime", language_code="en", server_vad=vad,
                           keyterms=keyterms[:KEYTERM_MAX] if keyterms else NOT_GIVEN,
                           api_key=os.environ.get("ELEVENLABS_API_KEY") or os.environ.get("ELEVEN_API_KEY"))
        # STT_ELEVEN_MODEL=scribe_v3_live: the plugin (1.8.13) only streams for scribe_v2_realtime, so it is built as
        # that and the socket's model_id swapped; v3 Live takes the same realtime protocol and keyterms.
        s._opts.model_id = scribe_model()
        return s
    model = _env("STT_MODEL", "deepgram/nova-3")
    extra: dict[str, Any] = {}
    if keyterms and model.startswith("deepgram/"):
        extra["keyterm"] = keyterms            # nova-3 and Flux keyterm prompting (STT_KEYTERMS=0 turns it off)
    if model.startswith("deepgram/flux"):
        # Flux hears and ends the turn in one model (TURN_DETECTION=stt uses its end of turn). Its defaults unless set.
        for k, cast in (("eot_threshold", float), ("eager_eot_threshold", float), ("eot_timeout_ms", int)):
            if _env(f"FLUX_{k.upper()}"):
                extra[k] = cast(_env(f"FLUX_{k.upper()}"))
        return inference.STT(model, language="en", extra_kwargs=extra or NOT_GIVEN)
    return inference.STT(model, language="en-AU", extra_kwargs=extra or NOT_GIVEN)


def scribe_model() -> str:
    return _env("STT_ELEVEN_MODEL", "scribe_v3_live")


async def _scribe_ok(timeout: float) -> bool:
    """Open a Scribe realtime session and close it again, sending no audio: True when it starts (key good, credit
    left, service up)."""
    import aiohttp
    key = os.environ.get("ELEVENLABS_API_KEY") or os.environ.get("ELEVEN_API_KEY")
    url = (f"wss://api.elevenlabs.io/v1/speech-to-text/realtime?model_id={scribe_model()}&audio_format=pcm_16000"
           "&commit_strategy=manual&language_code=en")
    try:
        async with aiohttp.ClientSession() as http:
            async with asyncio.timeout(timeout):
                async with http.ws_connect(url, headers={"xi-api-key": key or ""}) as ws:
                    msg = await ws.receive_json()
                    if msg.get("message_type") == "session_started":
                        return True
                    log.warning("Scribe check: %s", msg.get("message_type"))
                    return False
    except Exception as e:
        log.warning("Scribe check failed: %s", type(e).__name__)
        return False


async def pick_stt() -> str:
    """The STT provider for this call, chosen once at call start: the first in stt_chain() that passes its check.
    Only ElevenLabs is checked (LiveKit and Deepgram are taken as up); the last one is used without a check."""
    chain = stt_chain()
    for name in chain[:-1]:
        if name != "elevenlabs" or await _scribe_ok(_float("STT_CHECK_S", 2.0)):
            return name
        log.warning("STT %s not available at call start: this call uses the next one", name)
    return chain[-1]


def make_stt(business: dict | None = None, provider: str | None = None):
    """The session's speech-to-text: one provider for the whole call (provider, else the first in the chain). Unset
    env: exactly inference.STT(STT_MODEL, language="en-AU"), as before."""
    provider = provider or stt_chain()[0]
    # Scribe keeps its 100-term limit; Deepgram (direct, or nova-3 and Flux through LiveKit) gets the longer list
    terms = stt_keyterms(business, "scribe" if provider == "elevenlabs" else "deepgram") if _env("STT_KEYTERMS", "1") != "0" else []
    return make_one_stt(provider, terms)
