"""AnkiConnect, saved settings, and German pronunciation audio."""
import base64
import io
import json
from pathlib import Path

import requests

ANKI_URL = "http://localhost:8765"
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
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text())
    return {}


def save_config(config: dict):
    CONFIG_PATH.write_text(json.dumps(config, indent=2, ensure_ascii=False))


def tts_audio(text: str) -> bytes | None:
    """Speak singular/plural naturally instead of reading the separator."""
    try:
        from gtts import gTTS
        tts = gTTS(text=text.replace(" | ", ", "), lang="de")
        buf = io.BytesIO()
        tts.write_to_fp(buf)
        return buf.getvalue()
    except Exception:
        return None
