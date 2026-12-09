"""Pronunciation clips from three text-to-speech engines, independent of Qt.

A voice id is "engine/name":
  google/de                  gTTS, Google Translate's voices (free, online)
  edge/de-DE-KatjaNeural     Microsoft Edge's Read Aloud voices via edge-tts
                             (free, online, no key; unofficial, could stop working)
  piper/de_DE-thorsten-high  Piper, on this computer (each voice downloads once)
A clip's speed is a percentage of normal; speeds() lists what each engine offers.
Nothing here runs until a clip is asked for: engines are imported when used."""
import importlib.util
import io
import os
import re
import sys
import threading
import wave
from dataclasses import dataclass
from pathlib import Path

import requests

ENGINES = {
    "google": ("Google", "gTTS: Google Translate's voices. Free, online. Normal or slow speed only."),
    "edge": ("Microsoft Edge", "Neural voices of Edge's Read Aloud, through edge-tts. Free, online, no key. "
                               "An unofficial use of Microsoft's service: it could stop working."),
    "piper": ("Piper (offline)", "Runs on this computer. Each voice is downloaded once (size shown), "
                                 "then works without internet."),
}
# The Python package each engine needs.
_PACKAGES = {"google": "gtts", "edge": "edge_tts", "piper": "piper_tts"}
NORMAL_SPEED = 100
_STEPS = (50, 60, 70, 80, 90, 100, 110, 125, 150, 175, 200)   # Edge's rate and Piper's both span 0.5×–2×


@dataclass(frozen=True)
class Voice:
    id: str
    language: str      # "de" or "en": the content it may speak
    label: str
    download_mb: int = 0   # Piper: the one-time download

    @property
    def engine(self) -> str:
        return self.id.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.id.split("/", 1)[1]


def _catalog() -> list[Voice]:
    voices = [
        Voice("google/de", "de", "German"),
        Voice("google/en", "en", "English (US)"),
        Voice("google/en-co.uk", "en", "English (UK)"),
        Voice("google/en-com.au", "en", "English (Australia)"),
    ]
    # Edge's German voices of Germany (`edge-tts --list-voices`, December 2026). Others
    # it accepts (Katja, Conrad, Amala, Killian, Seraphina, Florian) come back in
    # Tanja's or Christoph's voice: the same length to the byte on any sentence.
    edge = [("de-DE-TanjaNeural", "Tanja · female"), ("de-DE-ChristophNeural", "Christoph · male"),
            ("en-US-AvaNeural", "Ava · female · US"), ("en-US-AndrewNeural", "Andrew · male · US"),
            ("en-US-EmmaNeural", "Emma · female · US"), ("en-US-BrianNeural", "Brian · male · US"),
            ("en-US-JennyNeural", "Jenny · female · US"), ("en-US-GuyNeural", "Guy · male · US"),
            ("en-GB-SoniaNeural", "Sonia · female · UK"), ("en-GB-RyanNeural", "Ryan · male · UK")]
    voices += [Voice(f"edge/{name}", name[:2], label) for name, label in edge]
    piper = [("de_DE-thorsten-high", "Thorsten · male · high quality", 114),
             ("de_DE-thorsten-medium", "Thorsten · male", 63),
             ("de_DE-kerstin-low", "Kerstin · female", 63),
             ("de_DE-ramona-low", "Ramona · female", 63),
             ("de_DE-eva_k-x_low", "Eva · female · small", 21),
             ("en_US-lessac-high", "Lessac · female · US · high quality", 114),
             ("en_US-ryan-high", "Ryan · male · US · high quality", 121),
             ("en_US-amy-medium", "Amy · female · US", 63),
             ("en_GB-cori-high", "Cori · female · UK · high quality", 114),
             ("en_GB-alan-medium", "Alan · male · UK", 63)]
    voices += [Voice(f"piper/{name}", name[:2], label, size) for name, label, size in piper]
    return voices


VOICES: dict[str, Voice] = {voice.id: voice for voice in _catalog()}


class TTSError(Exception):
    """A clip that couldn't be made; the message is for the user."""


def engine_available(engine: str) -> bool:
    """Its package is installed (checked without importing it)."""
    return importlib.util.find_spec(_PACKAGES[engine]) is not None


def engine_voices(engine: str, language: str) -> list[Voice]:
    return [voice for voice in VOICES.values() if voice.engine == engine and voice.language == language]


def speeds(engine: str) -> list[tuple[int, str]]:
    """(percent of normal, label) of each speed the engine offers: gTTS has only
    normal and slow; Edge and Piper go from half to double speed."""
    if engine == "google":
        return [(NORMAL_SPEED, "Normal"), (50, "Slow")]
    return [(step, "1× (normal)" if step == NORMAL_SPEED else f"{step / 100:g}×") for step in _STEPS]


def token_voices(settings: dict, spoken: dict[str, str]) -> dict[str, tuple[str, int]]:
    """(voice, speed) saved for each spoken token (`spoken`: token → language)
    whose voice is known and speaks its language; a speed the voice's engine
    doesn't offer is normal. Tokens without a voice are left out."""
    saved, saved_speeds = settings.get("voices", {}), settings.get("speeds", {})
    chosen = {}
    for token, language in spoken.items():
        voice = VOICES.get(saved.get(token))
        if voice is None or voice.language != language:
            continue
        speed = saved_speeds.get(token, NORMAL_SPEED)
        chosen[token] = (voice.id, speed if speed in dict(speeds(voice.engine)) else NORMAL_SPEED)
    return chosen


def synthesize(voice_id: str, text: str, speed: int = NORMAL_SPEED, progress=None, cancelled=None) -> bytes:
    """Audio of `text` (MP3; Piper's WAV) in the voice, at `speed` percent of
    normal. `progress(fraction)` follows a Piper voice's download, which stops when
    `cancelled()` is true. Raises TTSError."""
    voice = VOICES.get(voice_id)
    if voice is None:
        raise TTSError(f"Unknown voice {voice_id}")
    label = ENGINES[voice.engine][0]
    text = text.replace(" | ", ", ")   # singular | plural, read naturally
    try:
        if voice.engine == "google":
            data = _google(voice.name, text, speed)
        elif voice.engine == "edge":
            data = _edge(voice.name, text, speed)
        else:
            data = _piper(voice.name, text, speed, progress, cancelled)
    except TTSError as exc:
        raise TTSError(f"{label}: {exc}") from exc
    except ImportError as exc:
        raise TTSError(f"{label} isn't installed ({exc.name})") from exc
    except Exception as exc:   # network and engine errors alike
        reason = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
        raise TTSError(f"{label} failed: {reason[:160]}") from exc
    if not data:
        raise TTSError(f"{label} returned no audio")
    return data


def _google(name: str, text: str, speed: int) -> bytes:
    from gtts import gTTS
    lang, _, tld = name.partition("-")
    buf = io.BytesIO()
    gTTS(text=text, lang=lang, tld=tld or "com", slow=speed < NORMAL_SPEED).write_to_fp(buf)
    return buf.getvalue()


def _edge(name: str, text: str, speed: int) -> bytes:
    import asyncio
    import edge_tts

    async def collect() -> bytes:
        audio = bytearray()
        async for chunk in edge_tts.Communicate(text, name, rate=f"{speed - NORMAL_SPEED:+d}%").stream():
            if chunk["type"] == "audio":
                audio += chunk["data"]
        return bytes(audio)

    return asyncio.run(collect())   # its own event loop, in the calling (worker) thread


# ── Piper ─────────────────────────────────────────────────────────────────────

_PIPER_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/{family}/{code}/{speaker}/{quality}/{name}{ext}"
_PIPER_NAME = re.compile(r"(?P<family>[^_]+)_[^-]+-(?P<speaker>[^-]+)-(?P<quality>.+)")
_piper_lock = threading.Lock()     # one download / synthesis at a time
_piper_loaded: dict[str, object] = {}


def voice_dir() -> Path:
    """Where Piper voices are kept (per user, outside the app)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "dict-anki" / "piper-voices"


def piper_downloaded(name: str) -> bool:
    folder = voice_dir()
    return (folder / f"{name}.onnx").exists() and (folder / f"{name}.onnx.json").exists()


def _download(url: str, path: Path, progress=None, cancelled=None):
    """`url` to `path` by way of a .part file, so an interrupted download isn't taken for a voice."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    try:
        with requests.get(url, stream=True, timeout=30, headers={"User-Agent": "dict-anki"}) as response:
            response.raise_for_status()
            total, done = int(response.headers.get("content-length") or 0), 0
            with open(part, "wb") as out:
                for chunk in response.iter_content(1 << 16):
                    if cancelled and cancelled():
                        raise TTSError("download cancelled")
                    out.write(chunk)
                    done += len(chunk)
                    if progress and total:
                        progress(done / total)
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


def _piper(name: str, text: str, speed: int, progress=None, cancelled=None) -> bytes:
    from piper_tts import PiperVoice
    from piper_tts.config import SynthesisConfig
    folder = voice_dir()
    model = folder / f"{name}.onnx"
    with _piper_lock:
        if not piper_downloaded(name):
            parts = _PIPER_NAME.fullmatch(name).groupdict()
            urls = {ext: _PIPER_URL.format(code=name.split("-")[0], name=name, ext=ext, **parts)
                    for ext in (".onnx.json", ".onnx")}
            _download(urls[".onnx.json"], folder / f"{name}.onnx.json", cancelled=cancelled)
            _download(urls[".onnx"], model, progress, cancelled)
        voice = _piper_loaded.get(name)
        if voice is None:
            voice = _piper_loaded[name] = PiperVoice.load(model, download_dir=folder)
        # Piper's speed is a length: longer is slower.
        length = (getattr(voice.config, "length_scale", None) or 1.0) * NORMAL_SPEED / speed
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            voice.synthesize_wav(text, wav, syn_config=SynthesisConfig(length_scale=length))
    return buf.getvalue()
