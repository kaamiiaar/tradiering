"""MODE=phonic: Phonic-1, a speech-to-speech model, as an optional receptionist (a test mode, not the default).

Phonic hears the caller's audio and answers in speech with no separate STT, LLM or TTS, and we can't bring our
own LLM. The same instructions and the same function tools as the cascade pipeline are handed to it through
LiveKit's plugin (`livekit-plugins-phonic`), so a call is comparable. Pure config lives here so it can be tested
without the plugin or a key; the plugin is imported only when the mode is selected, so the default pipeline never
depends on it.

Env (all optional except the key; `.env` is read by agent.py):
  PHONIC_API_KEY        required for MODE=phonic
  PHONIC_VOICE          default "mia" (female, moderate Australian accent); "derek" is the male Australian one
  PHONIC_MODEL          default "phonic_v1" (Phonic-1; pinned so a new server default can't change a comparison)
  PHONIC_AUDIO_SPEED    default 1.0 (Phonic's own default is 1.2, which is fast for a phone call)
  PHONIC_INTELLIGENCE   "standard" (default, lower latency) or "high"
  PHONIC_PRONUNCIATIONS JSON list of {"word": ..., "pronunciation": ...} (respellings, no SSML)
  PHONIC_PROMPT_EXTRA   text appended to the instructions (empty by default: same prompt as the pipeline)
"""
import json, os

DEFAULT_VOICE = "mia"
DEFAULT_MODEL = "phonic_v1"
VALID_MODELS = ("phonic_v0_5", "phonic_v1", "phonic_v1_1")

# Suburbs a Melbourne tradie hears all day; boosted_keywords make the speech recognition favour them.
SUBURBS = ["Coburg", "Craigieburn", "Moonee Ponds", "Brunswick", "Preston", "Reservoir", "Thornbury", "Northcote",
           "Heidelberg", "Heidelberg West", "Ivanhoe", "Eltham", "Doncaster", "Templestowe", "Bundoora", "Epping",
           "Thomastown", "Lalor", "Mill Park", "Greensborough", "Essendon", "Footscray", "Fitzroy", "Richmond",
           "Box Hill", "Ringwood", "Glen Waverley", "Camberwell", "Hawthorn", "Kew", "Pascoe Vale", "Glenroy",
           "Broadmeadows", "Tullamarine", "Sunbury", "Williamstown", "Yarraville", "Werribee"]


def options(business: dict, env=None) -> dict:
    """Keyword arguments for `livekit.plugins.phonic.realtime.RealtimeModel` (no api_key: the plugin reads PHONIC_API_KEY)."""
    env = os.environ if env is None else env
    model = env.get("PHONIC_MODEL", DEFAULT_MODEL)
    if model not in VALID_MODELS:
        raise ValueError(f"PHONIC_MODEL must be one of {VALID_MODELS}, got {model!r}")
    level = env.get("PHONIC_INTELLIGENCE", "standard")
    if level not in ("standard", "high"):
        raise ValueError(f"PHONIC_INTELLIGENCE must be standard or high, got {level!r}")
    words = [business["name"], business.get("owner", "")] + SUBURBS
    keywords = list(dict.fromkeys(w for w in words if w))     # unique, in order
    opts = {
        "voice": env.get("PHONIC_VOICE", DEFAULT_VOICE),
        "phonic_model": model,
        "intelligence_level": level,
        "audio_speed": float(env.get("PHONIC_AUDIO_SPEED", "1.0")),
        "boosted_keywords": keywords,
        "default_language": "en",
    }
    if env.get("PHONIC_PRONUNCIATIONS"):
        opts["pronunciation_dictionary"] = json.loads(env["PHONIC_PRONUNCIATIONS"])
    return opts


def instructions(base: str, env=None) -> str:
    env = os.environ if env is None else env
    extra = env.get("PHONIC_PROMPT_EXTRA", "").strip()
    return f"{base}\n\n{extra}" if extra else base


def make_model(business: dict, env=None):
    """The LiveKit realtime model. Raises a clear error if the key or the plugin is missing."""
    env = os.environ if env is None else env
    if not env.get("PHONIC_API_KEY"):
        raise RuntimeError("MODE=phonic needs PHONIC_API_KEY (put it in .env)")
    try:
        from livekit.plugins.phonic.realtime import RealtimeModel
    except ImportError as e:
        raise RuntimeError("MODE=phonic needs the plugin: uv pip install -p .venv -r requirements.txt") from e
    return RealtimeModel(api_key=env["PHONIC_API_KEY"], **options(business, env))
