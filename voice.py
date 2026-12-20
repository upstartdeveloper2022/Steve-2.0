"""
voice.py - Steve's voice: speech-to-text and text-to-speech through Groq.

This file is a Flask Blueprint. app.py only needs these two lines after
`app = Flask(__name__)`:

    import voice
    app.register_blueprint(voice.bp)

Routes
    GET  /voice/ping         quick wiring check
    POST /voice/speak        JSON {"text": "..."}  ->  {"clips": [base64 wav, ...]}
    POST /voice/transcribe   multipart form field "audio"  ->  {"text": "..."}

Design notes
    * Nothing in /chat or the Sprint files is touched. Voice is a layer
      around the same text conversation.
    * API keys are NOT stored here. They are read from the environment the
      same way app.py reads them (GROQ_API_KEYS, GROQ_API_KEY,
      GROQ_API_KEY_2, ...). Clients are created on the first request, after
      app.py has finished loading .env.
    * Do NOT add `import app` to this file: app.py imports voice, so that
      would make the two files import each other.
    * Errors never include provider details; the browser only sees a short
      generic code.
"""

import base64
from concurrent.futures import ThreadPoolExecutor
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict

from flask import Blueprint, jsonify, request

bp = Blueprint("voice", __name__, url_prefix="/voice")

# ─────────────────────────────────────────────
# Settings - change voice/model names here only
# ─────────────────────────────────────────────
TTS_MODEL = "canopylabs/orpheus-v1-english"
TTS_VOICE = "troy"
TTS_FORMAT = "wav"

# Speech-to-text. whisper-large-v3 is a little slower than
# whisper-large-v3-turbo but noticeably better on names, dates and numbers.
# Set STEVE_STT_MODEL=whisper-large-v3-turbo in .env to switch back.
# (Read at request time, because .env is loaded after this file is imported.)
STT_MODEL_DEFAULT = "whisper-large-v3"

# Doctors Steve knows about. These are the same fictional-demo names that live
# in app.py; if you ever publish this file, swap them for invented ones.
PROVIDER_NAMES = ("Mitchell", "Stroman", "Chen", "Patel", "Anderson",
                  "Thompson", "Brooks")

# Pharmacy names Whisper should expect. Add the ones you test with; these are
# demo names, so swap them for invented ones if you ever publish this file.
PHARMACY_NAMES = ("Hobbs Pharmacy", "Phelps Pharmacy", "Walgreens", "CVS",
                  "Publix", "Walmart")

# Whisper spells unfamiliar words better when it is told what to expect.
# Override with STEVE_STT_PROMPT in .env if you want different wording.
STT_PROMPT_DEFAULT = (
    "A patient calling a primary care office. The caller gives a first and "
    "last name, a date of birth such as October 5th, 1965, a phone number, "
    "a pharmacy, and a medication. Doctors: "
    + ", ".join("Dr. " + name for name in PROVIDER_NAMES)
    + ". Medications: Xanax, Lisinopril, Rosuvastatin, Prolia, Metformin."
    " Pharmacies: " + ", ".join(PHARMACY_NAMES) + "."
    " Phone numbers have ten digits."
    " Short answers are common, such as five days, 20 milligrams, or yes."
)

# A segment Whisper itself thinks is probably silence AND is low confidence
# is almost always a hallucination ("Yes.", "Thank you.") - throw it away.
NO_SPEECH_LIMIT = 0.8
LOGPROB_FLOOR = -1.2
# Repetition loops ("the the the the") have a very high compression ratio.
COMPRESSION_LIMIT = 2.4

# Groq's Orpheus limit is 200 characters per request; stay a little under.
MAX_CHARS = 190
# Safety cap on how many pieces one reply may be split into.
MAX_CLIPS = 16
# Groq's free Orpheus allowance is small (about 10 requests a minute and 100 a
# day per key), so every request is precious: sentences are packed into as few
# clips as possible. Lower PACK_CHARS (say 120) only if you have a paid Groq
# plan and want shorter clips; short clips cost more requests.
PACK_CHARS = 190
PARALLEL_CLIPS = 2

VOICE_ERROR = {"error": "voice_unavailable"}


class VoiceUnavailable(RuntimeError):
    """Raised when no configured Groq key could serve a voice request."""


# ─────────────────────────────────────────────
# Groq clients (lazy) and key failover
# ─────────────────────────────────────────────
_clients = []


def _collect_keys():
    keys = []

    def add(raw):
        for candidate in raw.split(","):
            candidate = candidate.strip()
            if candidate and candidate not in keys:
                keys.append(candidate)

    add(os.environ.get("GROQ_API_KEYS", ""))
    add(os.environ.get("GROQ_API_KEY", ""))
    index = 2
    misses = 0
    while index <= 50 and misses < 3:
        candidate = os.environ.get(f"GROQ_API_KEY_{index}", "").strip()
        if candidate:
            add(candidate)
            misses = 0
        else:
            misses += 1
        index += 1
    return keys


def _get_clients():
    global _clients
    if not _clients:
        from groq import Groq
        _clients = [Groq(api_key=key) for key in _collect_keys()]
    return _clients


_cooldown_until = {}          # key index -> time.time() until which it is rate limited


def _is_rate_limit(exc):
    return type(exc).__name__ == "RateLimitError" or getattr(exc, "status_code", None) == 429


def _retry_after_seconds(exc):
    try:
        return min(120.0, max(1.0, float(exc.response.headers.get("retry-after", 30))))
    except Exception:  # noqa: BLE001
        return 30.0


def _with_failover(label, call):
    """Run call(client) against each configured key until one works. A key
    that just hit Groq's rate limit is skipped for a while."""
    clients = _get_clients()
    if not clients:
        raise VoiceUnavailable("no_groq_key_configured")
    now = time.time()
    order = sorted(range(len(clients)), key=lambda i: _cooldown_until.get(i, 0) > now)
    last_error = None
    rate_limited = 0
    for idx in order:
        try:
            return call(clients[idx])
        except Exception as exc:  # noqa: BLE001 - log class only, never the body
            last_error = exc
            if _is_rate_limit(exc):
                rate_limited += 1
                wait = _retry_after_seconds(exc)
                _cooldown_until[idx] = time.time() + wait
                print(f"[voice:{label}] key#{idx + 1}/{len(clients)} hit Groq's "
                      f"RATE LIMIT (retry in about {wait:.0f}s)")
            else:
                print(f"[voice:{label}] key#{idx + 1}/{len(clients)} "
                      f"failed ({type(exc).__name__})")
    if rate_limited == len(clients):
        raise VoiceUnavailable("rate_limited") from last_error
    raise VoiceUnavailable(f"all_keys_failed_{label}") from last_error


# Steve repeats himself a lot (the greeting, "anything else?"). Remembering the
# audio saves Groq requests and makes repeats instant.
_audio_cache = OrderedDict()
_audio_lock = threading.Lock()
AUDIO_CACHE_SIZE = 64


# ─────────────────────────────────────────────
# Making Steve's text sound right when spoken
# ─────────────────────────────────────────────
_MONTHS = [
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
]
_TITLES = {"Dr": "Doctor", "Mr": "Mister", "Mrs": "Missus", "Ms": "Ms",
           "St": "St", "Jr": "Junior", "Sr": "Senior"}


def _say_date(match):
    month, day, year = int(match.group(1)), int(match.group(2)), match.group(3)
    if 1 <= month <= 12 and 1 <= day <= 31:
        return f"{_MONTHS[month - 1]} {day}, {year}"
    return match.group(0)


def _say_phone(match):
    groups = [" ".join(group) for group in match.groups()]
    return ", ".join(groups)


def prepare_for_speech(text):
    """Turn a chat reply into text that reads naturally aloud."""
    if not text:
        return ""
    text = text.replace("\r", "")
    text = re.sub(r"\(pause\)", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[*_`#]+", "", text)

    # Bullet/list lines become sentences.
    lines = []
    for line in text.split("\n"):
        line = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s+", "", line).strip()
        if not line:
            continue
        if line[-1] not in ".!?":
            line += "."
        lines.append(line)
    text = " ".join(lines)

    # "Dr." and friends: drop the period so it is not read as a sentence end.
    text = re.sub(
        r"\b(Dr|Mr|Mrs|Ms|St|Jr|Sr)\.",
        lambda m: _TITLES[m.group(1)],
        text,
    )

    text = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", _say_date, text)
    text = re.sub(r"\b(\d{3})[-.\s](\d{3})[-.\s](\d{4})\b", _say_phone, text)
    text = re.sub(r"\b(\d{1,2}):00\s*([AaPp])\.?[Mm]\.?", r"\1 \2M", text)
    text = re.sub(r"\s*@\s*", " at ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


def _pack(pieces, limit):
    """Pack pieces into chunks no longer than limit characters."""
    chunks = []
    current = ""
    for piece in pieces:
        if current and len(current) + 1 + len(piece) <= limit:
            current += " " + piece
        else:
            if current:
                chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return chunks


def _split_long_sentence(sentence, limit):
    if len(sentence) <= limit:
        return [sentence]
    # Prefer breaking after commas / semicolons / colons.
    pieces = re.split(r"(?<=[,;:])\s+", sentence)
    result = []
    for piece in pieces:
        if len(piece) <= limit:
            result.append(piece)
        else:
            result.extend(_pack(piece.split(" "), limit))
    return _pack(result, limit)


def split_for_speech(text, limit=MAX_CHARS):
    """Split text into chunks of at most `limit` characters, on sentence
    boundaries where possible."""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    pieces = []
    for sentence in sentences:
        sentence = sentence.strip()
        if sentence:
            pieces.extend(_split_long_sentence(sentence, limit))
    return _pack(pieces, min(limit, PACK_CHARS))


# ─────────────────────────────────────────────
# Groq calls
# ─────────────────────────────────────────────
def _synthesize(text):
    """Return audio bytes (wav) for one chunk of text."""

    def call(client):
        response = client.audio.speech.create(
            model=TTS_MODEL,
            voice=TTS_VOICE,
            input=text,
            response_format=TTS_FORMAT,
        )
        handle, path = tempfile.mkstemp(suffix="." + TTS_FORMAT)
        os.close(handle)
        try:
            response.write_to_file(path)
            with open(path, "rb") as audio_file:
                return audio_file.read()
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    with _audio_lock:
        cached = _audio_cache.get(text)
        if cached is not None:
            _audio_cache.move_to_end(text)
            return cached
    audio_bytes = _with_failover("speak", call)
    with _audio_lock:
        _audio_cache[text] = audio_bytes
        while len(_audio_cache) > AUDIO_CACHE_SIZE:
            _audio_cache.popitem(last=False)
    return audio_bytes


def _debug_enabled():
    return os.environ.get("STEVE_VOICE_DEBUG", "").strip().lower() in (
        "1", "true", "yes", "on")


def _stt_model():
    return os.environ.get("STEVE_STT_MODEL", "").strip() or STT_MODEL_DEFAULT


def _stt_prompt():
    return os.environ.get("STEVE_STT_PROMPT", "").strip() or STT_PROMPT_DEFAULT


def _field(obj, name, default=None):
    """Read a field from either a dict or an SDK object (Groq's response
    objects keep unknown fields such as `segments` in model_extra)."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        value = obj.get(name)
    else:
        value = getattr(obj, name, None)
        if value is None:
            extra = getattr(obj, "model_extra", None) or {}
            value = extra.get(name)
    return default if value is None else value


def _normalize(text):
    return re.sub(r"[^a-z0-9 ]+", "", text.lower()).strip()


def _is_prompt_echo(text, prompt):
    """Whisper sometimes answers an unclear clip by repeating its prompt.
    Only long matches count, so a real "Dr. Mitchell." is never discarded."""
    normalized = _normalize(text)
    return len(normalized) >= 40 and normalized in _normalize(prompt)


_FILLER_ONLY = re.compile(
    r"^(?:ah+|uh+|um+|er+|hmm+|mm+|huh|eh|sir|ma'?am|madam)[\s.!?,]*$", re.I)


# Whisper invents these when it hears silence or room noise (they come from
# its training data of subtitled videos). Steve must treat them as "nothing
# heard", never as something the patient said.
_HALLUCINATED = re.compile(
    r"(?:subtitles?|captions?|transcri\w*|translated?)\s+(?:by|from)\b[^.!?]*"
    r"|[^.!?]*\bamara\s?org\b[^.!?]*"
    r"|thank(?:s| you)\s+for\s+(?:watching|listening)\b[^.!?]*"
    r"|please\s+(?:like\s+and\s+)?subscribe\b[^.!?]*"
    r"|see\s+you\s+(?:in\s+the\s+)?next\s+(?:video|time)\b[^.!?]*",
    re.I)


def tidy_transcript(text):
    """Fix small Whisper habits before Steve sees the text:
    - a stuttered first letter ("D. Dr. Mitchell")
    - Doctor garbled before a known doctor's name ("Dd. Mitchell" -> "Dr. Mitchell")
    - a lone filler sound ("Ah.") or a lone "Sir." (the real answer was clipped)
      is treated as nothing heard, so Steve asks again instead of guessing"""
    text = re.sub(r"amara\.org", "amara org", text, flags=re.I)  # keep its dot from ending the match
    text = _HALLUCINATED.sub(" ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    if not re.search(r"\w", text):
        return ""
    text = re.sub(r"\b([A-Za-z])\1?\.?\s+(?=\1[A-Za-z]*\.?\s)", "", text, flags=re.I)
    doctors = "|".join(re.escape(name) for name in PROVIDER_NAMES)
    text = re.sub(
        r"\b(?:(?:d{1,3}r?|dee|doctor|doc)\.?\s+)+(?=(?:%s)\b)" % doctors,
        "Dr. ", text, flags=re.I)
    text = text.strip()
    return "" if _FILLER_ONLY.match(text) else text


def clean_transcript(result, prompt=""):
    """Turn a verbose_json transcription into (text, kept, dropped),
    discarding segments that look like silence or hallucination."""
    segments = _field(result, "segments") or []
    if not segments:
        text = str(_field(result, "text", "") or "").strip()
        if _is_prompt_echo(text, prompt):
            return "", 0, 1
        return text, (1 if text else 0), 0
    kept, dropped = [], 0
    for segment in segments:
        text = str(_field(segment, "text", "") or "").strip()
        if not text:
            continue
        no_speech = float(_field(segment, "no_speech_prob", 0) or 0)
        logprob = float(_field(segment, "avg_logprob", 0) or 0)
        compression = float(_field(segment, "compression_ratio", 0) or 0)
        if ((no_speech > NO_SPEECH_LIMIT and logprob < LOGPROB_FLOOR)
                or compression > COMPRESSION_LIMIT):
            dropped += 1
            continue
        kept.append(text)
    text = " ".join(kept).strip()
    if _is_prompt_echo(text, prompt):
        return "", 0, dropped + len(kept)
    return text, len(kept), dropped


def _transcribe(filename, data):
    prompt = _stt_prompt()
    model = _stt_model()

    def call(client):
        return client.audio.transcriptions.create(
            file=(filename, data),
            model=model,
            prompt=prompt,
            language="en",
            response_format="verbose_json",
            temperature=0.0,
        )

    result = _with_failover("transcribe", call)
    text, kept, dropped = clean_transcript(result, prompt)
    text = tidy_transcript(text)
    print(f"[voice:transcribe] {len(data) / 1024:.1f} KB, model {model}, "
          f"{kept} segment(s) kept, {dropped} dropped")
    if _debug_enabled():
        print(f"[voice:transcribe] heard: {text!r}")
    return text


def _save_debug_clip(filename, data):
    """STEVE_VOICE_DEBUG=1 only: keep the last clip so you can play it back
    and hear exactly what the microphone captured. Overwritten every time."""
    extension = os.path.splitext(filename)[1] or ".webm"
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "voice_debug_last" + extension)
    try:
        with open(path, "wb") as clip:
            clip.write(data)
    except OSError:
        pass


# ─────────────────────────────────────────────
# Routes
# ─────────────────────────────────────────────
def _save_debug_speak(index, data):
    """STEVE_VOICE_DEBUG=1 only: keep each clip Steve speaks. Play
    voice_debug_speak_0.wav in any player: static there = the TTS audio itself;
    clean there = the static is added in the browser or by your speakers."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        f"voice_debug_speak_{index}.wav")
    try:
        with open(path, "wb") as clip:
            clip.write(data)
    except OSError:
        pass


@bp.route("/ping")
def ping():
    return jsonify({"ok": True, "voice": TTS_VOICE})


@bp.route("/speak", methods=["POST"])
def speak():
    payload = request.get_json(silent=True) or {}
    spoken = prepare_for_speech(str(payload.get("text", "")))
    chunks = split_for_speech(spoken)
    if len(chunks) > MAX_CLIPS:
        print(f"[voice:speak] reply split into {len(chunks)} pieces; "
              f"speaking the first {MAX_CLIPS}")
        chunks = chunks[:MAX_CLIPS]
    if not chunks:
        return jsonify({"clips": [], "format": TTS_FORMAT})
    try:
        with ThreadPoolExecutor(max_workers=PARALLEL_CLIPS) as pool:
            audio_list = list(pool.map(_synthesize, chunks))   # keeps order
        clips = []
        for index, audio_bytes in enumerate(audio_list):
            if _debug_enabled() and index < 4:
                _save_debug_speak(index, audio_bytes)
            clips.append(base64.b64encode(audio_bytes).decode("ascii"))
    except VoiceUnavailable as exc:
        if "rate_limited" in str(exc):
            return jsonify({"error": "voice_rate_limited"}), 503
        return jsonify(VOICE_ERROR), 503
    return jsonify({"clips": clips, "format": TTS_FORMAT})


@bp.route("/transcribe", methods=["POST"])
def transcribe():
    audio = request.files.get("audio")
    if audio is None:
        return jsonify({"error": "no_audio"}), 400
    data = audio.read()
    if len(data) < 1000:
        # Too little audio to contain speech (an accidental click).
        return jsonify({"text": ""})
    filename = audio.filename or "speech.webm"
    if _debug_enabled():
        _save_debug_clip(filename, data)
    try:
        text = _transcribe(filename, data)
    except VoiceUnavailable:
        return jsonify(VOICE_ERROR), 503
    return jsonify({"text": text.strip()})
