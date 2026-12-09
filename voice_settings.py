"""Voices: the worker that makes clips, and the preview's Settings dialog, where
each kind of content @Audio speaks gets its own voice and speed. Only ▶ Preview
there calls a voice service; picking a voice calls none."""
import os
import tempfile

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

from cards import DEFAULT_VOICES, NORMAL_SPEED, SPOKEN, speech
from tts import ENGINES, VOICES, TTSError, engine_available, engine_voices, piper_downloaded, speeds, \
    synthesize, token_voices
from widgets import primary

# Spoken when the card has nothing for a token (no example sentences, say).
_SAMPLES = {"de": "Guten Morgen! Wie geht es dir?", "en": "Good morning! How are you?"}
_GREY = "color: #888; font-size: 11px;"
_RED = "color: #f48771; font-size: 11px;"


def voice_title(voice_id: str, speed: int = NORMAL_SPEED) -> str:
    voice = VOICES[voice_id]
    title = f"{ENGINES[voice.engine][0]} — {voice.label}"
    return title if speed == NORMAL_SPEED else f"{title} · {dict(speeds(voice.engine))[speed]}"


class AudioWorker(QThread):
    """Clips for (voice, text, speed) requests, one after another."""
    ready = pyqtSignal(str, str, int, bytes)    # voice, text, speed, audio
    error = pyqtSignal(str)
    progress = pyqtSignal(str, int)             # voice, percent of a Piper voice's download

    def __init__(self, requests: list[tuple[str, str, int]]):
        super().__init__()
        self.requests = requests

    def run(self):
        for voice, text, speed in self.requests:
            if self.isInterruptionRequested():
                return
            shown = [-1]

            def progress(fraction: float, voice=voice):
                percent = int(fraction * 100)
                if percent != shown[0]:   # a signal per percent, not per chunk
                    shown[0] = percent
                    self.progress.emit(voice, percent)

            try:
                data = synthesize(voice, text, speed, progress, self.isInterruptionRequested)
            except TTSError as exc:
                if not self.isInterruptionRequested():
                    self.error.emit(str(exc))
                continue
            self.ready.emit(voice, text, speed, data)


class VoiceSettingsDialog(QDialog):
    """A voice and speed for each spoken token. ▶ Preview speaks this card's text
    with them (once: it plays again from memory). settings() is what Save keeps;
    `clips` holds the card's clips made already (given) and the previews made,
    which the card can use as they are."""
    def __init__(self, card: dict, settings: dict, clips: dict | None = None, parent=None):
        super().__init__(parent)
        self.card = card
        self.clips: dict[tuple[str, str, int], bytes] = dict(clips or {})
        self._rows: dict[str, tuple[QComboBox, QComboBox, QComboBox, QPushButton]] = {}
        self._worker: AudioWorker | None = None
        self._tmp_audio: dict[tuple[str, str, int], str] = {}
        self._player = QMediaPlayer()
        self._aout = QAudioOutput()
        self._player.setAudioOutput(self._aout)
        self._build_ui(settings)

    def _build_ui(self, settings: dict):
        self.setWindowTitle("Voice Settings")
        self.setStyleSheet("QGroupBox QLabel { background: transparent; }")   # labels on the box's colour
        vbox = QVBoxLayout(self)
        vbox.setSpacing(12)
        vbox.setContentsMargins(18, 18, 18, 18)

        intro = QLabel("The voice and speed @Audio uses for each kind of content. ▶ Preview speaks this "
                       "card's text with them; nothing calls a voice service until you press it.")
        intro.setWordWrap(True)
        intro.setStyleSheet(_GREY)
        vbox.addWidget(intro)

        box = QGroupBox("Voices")
        grid = QGridLayout(box)
        grid.setContentsMargins(12, 14, 12, 12)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for column, title in enumerate(("Engine", "Voice", "Speed"), start=1):
            header = QLabel(title)
            header.setStyleSheet(_GREY)
            grid.addWidget(header, 0, column)
        chosen = token_voices(settings, SPOKEN)
        for row, (token, language) in enumerate(SPOKEN.items(), start=1):
            label = QLabel(f"@{token}")
            engine_box, voice_box, speed_box = QComboBox(), QComboBox(), QComboBox()
            for engine, (name, about) in ENGINES.items():
                available = engine_available(engine)
                engine_box.addItem(name if available else f"{name} (not installed)", engine)
                index = engine_box.count() - 1
                engine_box.setItemData(index, about, Qt.ItemDataRole.ToolTipRole)
                if not available:
                    engine_box.model().item(index).setEnabled(False)
            voice_box.setMinimumWidth(280)
            speed_box.setToolTip("Speaking speed: Edge and Piper from 0.5× to 2×, Google normal or slow")
            button = QPushButton("▶  Preview")
            button.setToolTip("Speak this card's text in the voice and speed picked")
            self._rows[token] = (engine_box, voice_box, speed_box, button)
            voice, speed = chosen.get(token, (DEFAULT_VOICES[language], NORMAL_SPEED))
            engine_box.setCurrentIndex(engine_box.findData(VOICES[voice].engine))
            self._fill(token, voice, speed)
            engine_box.currentIndexChanged.connect(lambda _index, t=token: self._fill(t))
            button.clicked.connect(lambda _checked=False, t=token: self._preview(t))
            grid.addWidget(label, row, 0)
            grid.addWidget(engine_box, row, 1)
            grid.addWidget(voice_box, row, 2)
            grid.addWidget(speed_box, row, 3)
            grid.addWidget(button, row, 4)
        grid.setColumnStretch(2, 1)
        vbox.addWidget(box)

        self._status = QLabel()
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setWordWrap(True)
        self._status.setStyleSheet(_GREY)
        vbox.addWidget(self._status)
        vbox.addStretch()

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.setMinimumHeight(30)
        cancel.clicked.connect(self.reject)
        save = QPushButton("Save")
        save.setMinimumHeight(30)
        save.setFixedWidth(100)
        primary(save)
        save.setDefault(True)
        save.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addSpacing(6)
        buttons.addWidget(save)
        vbox.addLayout(buttons)

    # ── choices ───────────────────────────────────────────────────────────

    def _voice_text(self, voice) -> str:
        if voice.engine != "piper":
            return voice.label
        return voice.label + (" · downloaded" if piper_downloaded(voice.name)
                              else f" · {voice.download_mb} MB download")

    def _fill(self, token: str, selected: str | None = None, speed: int | None = None):
        """The engine's voices for the token's language and its speeds: `selected`
        (else the engine's first voice) and `speed` (else the offered speed
        nearest the one picked before)."""
        engine_box, voice_box, speed_box, _button = self._rows[token]
        engine = engine_box.currentData()
        if speed is None:
            speed = speed_box.currentData() or NORMAL_SPEED
        voice_box.clear()
        for voice in engine_voices(engine, SPOKEN[token]):
            voice_box.addItem(self._voice_text(voice), voice.id)
        voice_box.setCurrentIndex(max(0, voice_box.findData(selected)))
        offered = speeds(engine)
        nearest = min(offered, key=lambda option: (abs(option[0] - speed), option[0] != NORMAL_SPEED))[0]
        speed_box.clear()
        for value, label in offered:
            speed_box.addItem(label, value)
        speed_box.setCurrentIndex(speed_box.findData(nearest))

    def voices(self) -> dict[str, tuple[str, int]]:
        """(voice, speed) picked for each token."""
        return {token: (voice_box.currentData(), speed_box.currentData())
                for token, (_engine, voice_box, speed_box, _button) in self._rows.items()}

    def settings(self) -> dict:
        """What Save keeps: config["tts"]."""
        picked = self.voices()
        return {"voices": {token: voice for token, (voice, _speed) in picked.items()},
                "speeds": {token: speed for token, (_voice, speed) in picked.items()}}

    # ── preview ───────────────────────────────────────────────────────────

    def sample(self, token: str) -> str:
        """What ▶ Preview speaks: the clip's own text, so a preview can go on the card."""
        return speech(self.card, token)[1] or _SAMPLES[SPOKEN[token]]

    def _preview(self, token: str):
        voice, speed = self.voices()[token]
        request = (voice, self.sample(token), speed)
        if request in self.clips:
            self._play(request)
            return
        self._set_busy(True)
        self._status.setStyleSheet(_GREY)
        self._status.setText(f"Generating with {voice_title(voice, speed)}…")
        self._worker = AudioWorker([request])
        self._worker.ready.connect(self._on_ready)
        self._worker.error.connect(self._on_error)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(lambda: self._set_busy(False))
        self._worker.start()

    def _set_busy(self, busy: bool):
        """One preview at a time."""
        for *_boxes, button in self._rows.values():
            button.setEnabled(not busy)
        if not busy:   # a Piper voice may have been downloaded
            for _engine, voice_box, _speed, _button in self._rows.values():
                for index in range(voice_box.count()):
                    voice_box.setItemText(index, self._voice_text(VOICES[voice_box.itemData(index)]))

    def _on_ready(self, voice: str, text: str, speed: int, data: bytes):
        self.clips[(voice, text, speed)] = data
        self._status.setText(f"▶  {voice_title(voice, speed)}")
        self._play((voice, text, speed))

    def _on_error(self, message: str):
        self._status.setStyleSheet(_RED)
        self._status.setText(f"⚠  {message}")

    def _on_progress(self, voice: str, percent: int):
        self._status.setText(f"Downloading the Piper voice {VOICES[voice].label} "
                             f"(once, {VOICES[voice].download_mb} MB)… {percent}%")

    def _play(self, request: tuple[str, str, int]):
        if request not in self._tmp_audio:
            fd, path = tempfile.mkstemp(suffix=".wav" if request[0].startswith("piper/") else ".mp3")
            os.write(fd, self.clips[request])
            os.close(fd)
            self._tmp_audio[request] = path
        self._player.setSource(QUrl.fromLocalFile(self._tmp_audio[request]))
        self._player.play()

    def done(self, result):
        if self._worker and self._worker.isRunning():
            self._worker.requestInterruption()   # stops a Piper download too
            self._worker.wait()
        self._player.stop()
        self._player.setSource(QUrl())   # release the file before deleting it
        for path in self._tmp_audio.values():
            try:
                os.unlink(path)
            except OSError:
                pass
        self._tmp_audio.clear()
        super().done(result)
