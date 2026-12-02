"""AnkiConnect, saved settings, and German/English pronunciation audio."""
import base64
import io
import json
import locale
from pathlib import Path

import requests

# AnkiConnect listens on 127.0.0.1 only. "localhost" resolves to ::1 first on
# Windows, which costs ~2 s per request before falling back to IPv4.
ANKI_URL = "http://127.0.0.1:8765"
# Keep existing users' saved deck/model/field mappings.
CONFIG_PATH = Path.home() / ".dict_anki.json"


def anki(action, **params):
    r = requests.post(
        ANKI_URL,
        json={"action": action, "version": 6, "params": params},
        timeout=5,
    )
    r.raise_for_status()
    data = r.json()
    if data["error"]:
        raise RuntimeError(data["error"])
    return data["result"]


def store_anki_media(filename: str, data: bytes) -> str:
    """Store bytes in Anki's media folder. Returns the stored filename."""
    return anki("storeMediaFile", filename=filename, data=base64.b64encode(data).decode())


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    raw = CONFIG_PATH.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        # Older Windows builds saved in the ANSI code page (e.g. cp1252 "ö").
        text = raw.decode(locale.getpreferredencoding(False), errors="replace")
    return json.loads(text)


def save_config(config: dict):
    # Explicit UTF-8: Windows' default code page cannot encode every deck name.
    CONFIG_PATH.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")


def tts_audio(text: str, lang: str = "de") -> bytes | None:
    """Google TTS in the text's own language (an English voice for English).
    Singular/plural read naturally instead of the separator."""
    try:
        from gtts import gTTS
        tts = gTTS(text=text.replace(" | ", ", "), lang=lang)
        buf = io.BytesIO()
        tts.write_to_fp(buf)
        return buf.getvalue()
    except Exception:
        return None
