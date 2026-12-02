"""Preview, media selection, pronunciation, and adding one Anki note."""
import hashlib
from html import escape
import os
import tempfile

from PyQt6.QtCore import Qt, QThread, pyqtSignal, QUrl, QSize
from PyQt6.QtGui import QImage, QIcon, QPixmap
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtWidgets import (
    QApplication, QDialog, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QTabWidget, QGroupBox,
    QSizePolicy, QScrollArea, QButtonGroup, QToolButton, QFrame, QMenu,
)

from cards import FIELD_HELP, HTML_FIELDS
from integrations import anki, store_anki_media, tts_audio
from widgets import AutoFitLabel, ContentLabel, FitLineEdit, HtmlView, primary, spoken_german, strip_sound_tags

_IMG_BTN_STYLE = """
    QToolButton {
        border: 2px solid #3c3c3c;
        border-radius: 4px;
        background-color: #2d2d2d;
        font-size: 20px;
        color: #666;
    }
    QToolButton:checked {
        border: 3px solid #0078d4;
        background-color: #0d2d42;
    }
    QToolButton:hover { border-color: #606060; }
"""


def _audio_filename_for(text: str) -> str:
    """Deterministic filename: google-{sha1_in_5_groups}.mp3 (same format as HyperTTS)."""
    spoken = text.replace(" | ", ", ")
    h = hashlib.sha1(spoken.encode()).hexdigest()
    return f"google-{h[:8]}-{h[8:16]}-{h[16:24]}-{h[24:32]}-{h[32:40]}.mp3"


class ThumbnailLoader(QThread):
    ready = pyqtSignal(int, QPixmap, bytes)

    def __init__(self, images: list[dict]):
        super().__init__()
        self.images = images

    def run(self):
        import requests as _r
        for idx, img in enumerate(self.images):
            if self.isInterruptionRequested():
                return
            try:
                resp = _r.get(img["url"], timeout=5, headers={"User-Agent": "glosbe-anki/1.0"})
                resp.raise_for_status()
                data = resp.content
                px   = QPixmap()
                px.loadFromData(data)
                if not px.isNull():
                    self.ready.emit(idx, px, data)
            except Exception:
                pass


class AudioWorker(QThread):
    """Generates German TTS for the full formatted string via gTTS."""
    ready = pyqtSignal(bytes)
    error = pyqtSignal(str)

    def __init__(self, text: str):
        super().__init__()
        self.text = text

    def run(self):
        data = tts_audio(self.text)
        if data:
            self.ready.emit(data)
        else:
            self.error.emit("gTTS failed — check internet connection")


# ── Preview Dialog ────────────────────────────────────────────────────────────

class PreviewDialog(QDialog):
    def __init__(self, card: dict, images: list[dict],
                 audio_text: str,
                 deck: str, model: str, field_mapping: dict[str, str],
                 parent=None):
        super().__init__(parent)
        self.card          = card
        self.images        = images
        self.audio_text    = audio_text   # full formatted string, e.g. "der Tisch | die Tische"
        self.deck          = deck
        self.model         = model
        self.field_mapping = field_mapping

        self._audio_data: bytes | None  = None
        self._tmp_audio:  str   | None  = None
        self._img_data:   list[bytes | None] = [None] * len(images)
        self._img_btns:   list[QToolButton]  = []
        self._field_edits: dict[str, QLineEdit | QPlainTextEdit] = {}  # editable field widgets
        self._field_dirty: set[str]             = set()  # fields user has manually edited
        self._field_views: dict[str, HtmlView] = {}
        self._thumb_worker: ThumbnailLoader | None = None
        self._audio_worker: AudioWorker     | None = None

        self._player = QMediaPlayer()
        self._aout   = QAudioOutput()
        self._player.setAudioOutput(self._aout)

        self._build_ui()
        self._fit_width(initial=True)
        for edit in self._field_edits.values():
            edit.textChanged.connect(lambda *args: self._fit_width())
        self._start_workers()

    # ── construction ──────────────────────────────────────────────────────

    def _build_ui(self):
        self.setWindowTitle("Preview & Add")
        self.setMinimumSize(520, 500)

        outer = QVBoxLayout(self)
        content_scroll = QScrollArea()
        content_scroll.setWidgetResizable(True)
        content = QWidget()
        content_scroll.setWidget(content)
        outer.addWidget(content_scroll)
        vbox = QVBoxLayout(content)
        vbox.setSpacing(12)
        vbox.setContentsMargins(18, 18, 18, 18)

        hdr = AutoFitLabel(self.card["german"], max_px=15)
        hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.setStyleSheet("color: #9cdcfe;")
        hdr.setTextFormat(Qt.TextFormat.PlainText)
        vbox.addWidget(hdr)

        # ── Image picker ─────────────────────────────────────────────────
        if self.images:
            img_box = QGroupBox("Image (optional)")
            img_vbox = QVBoxLayout(img_box)
            img_vbox.setContentsMargins(10, 10, 10, 10)
            img_vbox.setSpacing(6)

            image_scroll = QScrollArea()
            image_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            image_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            image_scroll.setFixedHeight(118)
            image_scroll.setWidgetResizable(False)
            image_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

            container = QWidget()
            n = len(self.images) + 1
            container.setFixedSize(n * 136, 108)
            hlay = QHBoxLayout(container)
            hlay.setSpacing(8)
            hlay.setContentsMargins(4, 4, 4, 4)

            self._img_group = QButtonGroup(self)
            self._img_group.setExclusive(True)
            self._no_image_btn = QToolButton()
            self._no_image_btn.setText("No image")
            self._no_image_btn.setCheckable(True)
            self._no_image_btn.setChecked(True)
            self._no_image_btn.setFixedSize(128, 100)
            self._no_image_btn.setStyleSheet(_IMG_BTN_STYLE)
            self._img_group.addButton(self._no_image_btn, len(self.images))
            hlay.addWidget(self._no_image_btn)

            for idx, img in enumerate(self.images):
                btn = QToolButton()
                btn.setCheckable(True)
                btn.setFixedSize(128, 100)
                btn.setToolTip(img.get("description", ""))
                btn.setText("…")
                btn.setStyleSheet(_IMG_BTN_STYLE)
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.customContextMenuRequested.connect(
                    lambda pos, i=idx: self._on_img_context_menu(i, pos))
                self._img_group.addButton(btn, idx)
                hlay.addWidget(btn)
                self._img_btns.append(btn)

            image_scroll.setWidget(container)
            img_vbox.addWidget(image_scroll)

            self._img_caption = ContentLabel("No image selected")
            self._img_caption.setStyleSheet("color: #888; font-size: 11px;")
            img_vbox.addWidget(self._img_caption)

            self._img_group.idClicked.connect(self._on_img_clicked)

            vbox.addWidget(img_box)

        # ── Audio ─────────────────────────────────────────────────────────
        audio_row = QHBoxLayout()
        audio_row.setContentsMargins(0, 0, 0, 0)
        self._play_btn = QPushButton("🔊  Play")
        self._play_btn.setMinimumHeight(30)
        self._play_btn.setFixedWidth(90)
        self._play_btn.setEnabled(False)
        self._play_btn.clicked.connect(self._on_play)
        self._regen_btn = QPushButton("⟳  Regenerate")
        self._regen_btn.setMinimumHeight(30)
        self._regen_btn.setToolTip("Regenerate audio from the German word field (e.g. Front)")
        self._regen_btn.setEnabled(False)
        self._regen_btn.clicked.connect(self._on_regenerate)
        self._audio_lbl = ContentLabel("Generating audio…")
        self._audio_lbl.setStyleSheet("color: #888; font-size: 11px;")
        audio_row.addWidget(self._play_btn)
        audio_row.addSpacing(6)
        audio_row.addWidget(self._regen_btn)
        audio_row.addSpacing(8)
        audio_row.addWidget(self._audio_lbl)
        audio_row.addStretch()
        vbox.addLayout(audio_row)

        # ── Card / field preview ──────────────────────────────────────────
        prev_box  = QGroupBox("Card Preview")
        prev_vbox = QVBoxLayout(prev_box)
        prev_vbox.setContentsMargins(12, 10, 12, 10)
        prev_vbox.setSpacing(8)

        field_form = QFormLayout()
        field_form.setSpacing(8)
        for field, mapping in self.field_mapping.items():
            if mapping == "Skip":
                continue
            value = self._field_value(mapping)
            if mapping in HTML_FIELDS:
                tabs = QTabWidget()
                view = HtmlView()
                view.set_content(value)
                edit = QPlainTextEdit(value)
                edit.textChanged.connect(lambda f=field: self._on_field_edited(f))
                view.edited.connect(lambda html, f=field: self._on_preview_edited(f, html))
                view.setToolTip("Edit text directly. Expand examples or declension to edit them; HTML tab edits source.")
                tabs.addTab(view, "Edit / Preview")
                tabs.addTab(edit, "HTML")
                tabs.setFixedHeight(280 if mapping in ("English translation", "Declension") else 210)
                self._field_views[field] = view
                widget = tabs
            else:
                edit = FitLineEdit(value)
                edit.textEdited.connect(lambda _, f=field: self._field_dirty.add(f))
                widget = edit
            edit.setToolTip(FIELD_HELP[mapping])
            label = ContentLabel(f"<b>{escape(field)}</b><br><small>{escape(mapping)}</small>")
            field_form.addRow(label, widget)
            self._field_edits[field] = edit
        prev_vbox.addLayout(field_form)
        prev_vbox.addWidget(QLabel("Preview approximates field content; Anki note templates control final card layout."))
        vbox.addWidget(prev_box)
        content.setMinimumWidth(480)
        content_scroll.setMinimumHeight(min(content.sizeHint().height() + 8,
                                    int(self.screen().availableGeometry().height() * 0.7)))
        vbox.addStretch(1)

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet("color: #3c3c3c;")
        vbox.addWidget(sep2)

        bot = QHBoxLayout()
        bot.setContentsMargins(0, 4, 0, 0)
        self._status_lbl = QLabel()
        self._status_lbl.setStyleSheet("color: #888; font-size: 11px;")
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setMinimumHeight(34)
        cancel_btn.clicked.connect(self.reject)
        self._add_btn = QPushButton("Add to Anki")
        self._add_btn.setMinimumHeight(34)
        self._add_btn.setFixedWidth(120)
        primary(self._add_btn)
        self._add_btn.clicked.connect(self._on_add)
        bot.addWidget(self._status_lbl, 1)
        bot.addWidget(cancel_btn)
        bot.addSpacing(6)
        bot.addWidget(self._add_btn)
        outer.addLayout(bot)

    def _fit_width(self, initial: bool = False):
        """Grow (never shrink) the dialog so every field value is fully visible,
        up to 90% of the screen width."""
        screen = self.screen() or QApplication.primaryScreen()
        avail  = screen.availableGeometry()
        max_w  = int(avail.width() * 0.9)
        if initial:
            self.ensurePolished()  # apply stylesheet fonts before measuring text
            hint = self.sizeHint()
            self.resize(min(max(hint.width(), self.minimumWidth()), max_w),
                        max(hint.height(), self.minimumHeight()))
            return
        # Widen by however much the most cramped field lacks. Measured on the
        # edits directly: the layouts' cached size hints lag behind setText().
        short = max((e.sizeHint().width() - e.width() for e in self._field_edits.values()),
                    default=0)
        want  = min(self.width() + short, max_w)
        if want <= self.width():
            return
        # Grow symmetrically, then keep the window on screen.
        g = self.geometry()
        g.setLeft(g.left() - (want - g.width()) // 2)
        g.setWidth(want)
        frame = self.frameGeometry().width() - self.width()
        if g.right() + frame > avail.right():
            g.moveRight(avail.right() - frame)
        if g.left() < avail.left():
            g.moveLeft(avail.left())
        self.setGeometry(g)

    # ── Workers ───────────────────────────────────────────────────────────

    def _start_workers(self):
        if self.images:
            self._thumb_worker = ThumbnailLoader(self.images)
            self._thumb_worker.ready.connect(self._on_thumbnail)
            self._thumb_worker.start()
        self._start_audio_worker()

    def _start_audio_worker(self):
        self._regen_btn.setEnabled(False)
        self._audio_worker = AudioWorker(self.audio_text)
        self._audio_worker.ready.connect(self._on_audio_ready)
        self._audio_worker.error.connect(self._on_audio_error)
        self._audio_worker.start()

    def _on_thumbnail(self, idx: int, px: QPixmap, data: bytes):
        if idx < len(self._img_btns):
            self._img_data[idx] = data
            btn = self._img_btns[idx]
            btn.setText("")
            scaled = px.scaled(124, 96, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
            btn.setIcon(QIcon(scaled))
            btn.setIconSize(QSize(124, 96))
        self._refresh_preview()

    def _on_img_clicked(self, idx: int):
        self._img_caption.setText(self.images[idx].get("description", "")
                                  if idx < len(self.images) else "No image selected")
        for field, mapping in self.field_mapping.items():
            if mapping == "Image":
                self._field_dirty.discard(field)
        self._refresh_preview()

    def _on_img_context_menu(self, idx: int, pos):
        menu = QMenu(self)
        copy = menu.addAction("Copy")
        copy.setEnabled(self._img_data[idx] is not None)  # thumbnail not loaded yet
        copy.triggered.connect(lambda: self._copy_image(idx))
        menu.exec(self._img_btns[idx].mapToGlobal(pos))

    def _copy_image(self, idx: int):
        img = QImage.fromData(self._img_data[idx])
        if img.isNull():
            self._status_lbl.setText("Couldn't copy image")
            return
        QApplication.clipboard().setImage(img)
        self._status_lbl.setText("Image copied")

    def _on_audio_ready(self, data: bytes):
        self._discard_tmp_audio()
        self._audio_data = data
        self._play_btn.setEnabled(True)
        self._regen_btn.setEnabled(True)
        self._add_btn.setEnabled(True)
        filename = _audio_filename_for(self.audio_text)
        self._audio_lbl.setText(f"✓  {filename}")
        self._audio_lbl.setStyleSheet("color: #888; font-size: 11px;")
        self._refresh_preview()
        self._sync_sound_tags()
        self._on_play()  # auto-play when audio is ready

    def _on_audio_error(self, msg: str):
        self._regen_btn.setEnabled(True)
        self._add_btn.setEnabled(True)
        self._refresh_preview()
        self._sync_sound_tags()
        self._audio_lbl.setText(f"⚠  {msg}")
        self._audio_lbl.setStyleSheet("color: #f48771; font-size: 11px;")

    def _german_field_edit(self) -> QPlainTextEdit | None:
        for field, mapping in self.field_mapping.items():
            if mapping == "German word" and field in self._field_edits:
                return self._field_edits[field]
        return None

    def _on_regenerate(self):
        """Re-run TTS on the current text of the German word field (e.g. Front)."""
        edit = self._german_field_edit()
        text = spoken_german(edit.toPlainText()) if edit else self.audio_text
        if not text:
            return
        self.audio_text = text
        self._audio_data = None
        self._discard_tmp_audio()
        self._play_btn.setEnabled(False)
        self._add_btn.setEnabled(False)  # re-enabled once the new audio arrives
        self._audio_lbl.setText("Generating audio…")
        self._audio_lbl.setStyleSheet("color: #888; font-size: 11px;")
        self._start_audio_worker()

    def _sync_sound_tags(self):
        """Point the [sound:…] tag of user-edited German word / Audio fields at the
        current audio file, or drop the tag if there is no audio (non-edited fields
        are handled by _refresh_preview)."""
        tag = self._sound_tag()
        for field, mapping in self.field_mapping.items():
            if field in self._field_dirty and mapping in ("German word", "Audio"):
                value = strip_sound_tags(self._field_text(field))
                if mapping == "German word" and "<!-- pronunciation -->" in value:
                    value = value.replace("<!-- pronunciation -->", "<!-- pronunciation -->" + tag)
                else:
                    value = " ".join(filter(None, [value, tag]))
                self._set_field_text(field, value)

    # ── Audio playback ────────────────────────────────────────────────────

    def _on_play(self):
        if not self._audio_data:
            return
        if self._tmp_audio is None:
            fd, path = tempfile.mkstemp(suffix=".mp3")
            os.write(fd, self._audio_data)
            os.close(fd)
            self._tmp_audio = path
        self._player.setSource(QUrl.fromLocalFile(self._tmp_audio))
        self._player.play()

    def _discard_tmp_audio(self):
        self._player.stop()
        self._player.setSource(QUrl())  # release the file handle before deleting
        if self._tmp_audio and os.path.exists(self._tmp_audio):
            try:
                os.unlink(self._tmp_audio)
            except Exception:
                pass
        self._tmp_audio = None

    # ── Field preview ─────────────────────────────────────────────────────

    def _selected_img_idx(self) -> int | None:
        if not self.images or not hasattr(self, "_img_group"):
            return None
        cid = self._img_group.checkedId()
        return cid if 0 <= cid < len(self.images) else None

    def _img_ref(self) -> str:
        idx = self._selected_img_idx()
        if idx is None:
            return ""
        return f'<img src="dict_anki_glosbe_img_{self.images[idx]["id"]}.jpg">'

    def _sound_tag(self) -> str:
        return f"[sound:{_audio_filename_for(self.audio_text)}]" if self._audio_data else ""

    def _field_value(self, mapping: str) -> str:
        if mapping == "German word":
            return (self.card["german_html"]
                    .replace("<!-- pronunciation -->", "<!-- pronunciation -->" + self._sound_tag())
                    .replace("<!-- declension -->", self.card["declension"]))
        if mapping == "English translation":
            return '<div style="text-align:center">' + self.card["english_html"] + "</div>"
        if mapping == "Declension":
            return self.card["declension"]
        if mapping == "Image":
            return self._img_ref()
        if mapping == "Audio":
            return self._sound_tag()
        return ""

    def _field_text(self, field: str) -> str:
        edit = self._field_edits[field]
        return edit.toPlainText() if isinstance(edit, QPlainTextEdit) else edit.text()

    def _set_field_text(self, field: str, value: str):
        edit = self._field_edits[field]
        edit.blockSignals(True)
        if isinstance(edit, QPlainTextEdit):
            if edit.toPlainText() != value:
                cursor = edit.textCursor()
                cursor.select(cursor.SelectionType.Document)
                cursor.insertText(value)
            self._field_views[field].set_content(value, record=field in self._field_dirty)
        else:
            edit.setText(value)
        edit.blockSignals(False)

    def _on_field_edited(self, field: str):
        self._field_dirty.add(field)
        self._field_views[field].set_content(self._field_text(field), record=True)

    def _on_preview_edited(self, field: str, html: str):
        self._field_dirty.add(field)
        edit = self._field_edits[field]
        edit.blockSignals(True)
        if edit.toPlainText() != html:
            cursor = edit.textCursor()
            cursor.select(cursor.SelectionType.Document)
            cursor.insertText(html)
        edit.blockSignals(False)

    def _refresh_preview(self):
        for field, mapping in self.field_mapping.items():
            if field in self._field_edits and field not in self._field_dirty:
                self._set_field_text(field, self._field_value(mapping))

    # ── Add ───────────────────────────────────────────────────────────────

    def _on_add(self):
        self._add_btn.setEnabled(False)
        self._status_lbl.setText("Adding…")
        QApplication.processEvents()

        needs_img = "Image" in self.field_mapping.values()
        needs_audio = bool({"Audio", "German word"}.intersection(self.field_mapping.values()))

        # Store image
        if needs_img:
            idx = self._selected_img_idx()
            if idx is not None:
                raw = self._img_data[idx]
                if raw is None:
                    try:
                        import requests as _r
                        raw = _r.get(self.images[idx]["url"], timeout=5,
                                     headers={"User-Agent": "glosbe-anki/1.0"}).content
                    except Exception:
                        raw = None
                if raw:
                    img_filename = f"dict_anki_glosbe_img_{self.images[idx]['id']}.jpg"
                    try:
                        store_anki_media(img_filename, raw)
                    except Exception as e:
                        self._status_lbl.setText(f"Image store failed: {e}")
                        self._add_btn.setEnabled(True)
                        return

        # Store audio
        if needs_audio and self._audio_data:
            audio_filename = _audio_filename_for(self.audio_text)
            try:
                store_anki_media(audio_filename, self._audio_data)
            except Exception as e:
                self._status_lbl.setText(f"Audio store failed: {e}")
                self._add_btn.setEnabled(True)
                return

        # AnkiConnect stores field HTML verbatim; never escape the complete payload.
        fields = {field: self._field_text(field) for field in self._field_edits}
        try:
            anki("addNote", note={
                "deckName":  self.deck,
                "modelName": self.model,
                "fields":    fields,
                "options":   {"allowDuplicate": False},
                "tags":      ["glosbe"],
            })
        except (RuntimeError, OSError) as exc:
            self._status_lbl.setText(str(exc))
            self._add_btn.setEnabled(True)
            return
        self.accept()

    # ── Cleanup ───────────────────────────────────────────────────────────

    def done(self, result):
        for worker in (self._thumb_worker, self._audio_worker):
            if worker and worker.isRunning():
                worker.requestInterruption()
                worker.quit()
                worker.wait()
        self._discard_tmp_audio()
        super().done(result)


