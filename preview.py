"""Preview, media selection, pronunciation, and adding one Anki note."""
import os
import re
import tempfile
from html import escape

from bs4 import BeautifulSoup

from PyQt6.QtCore import Qt, QThread, pyqtSignal, QUrl, QSize
from PyQt6.QtGui import QImage, QIcon, QPixmap
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
from PyQt6.QtWidgets import (
    QApplication, QDialog, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QPushButton,
    QPlainTextEdit, QTabWidget, QGroupBox, QSizePolicy, QScrollArea, QButtonGroup, QToolButton, QFrame, QMenu,
)

from cards import SPOKEN, audio_filename, card_sides, clip_request, field_audio, parse_template, render_field
from integrations import anki, save_config, store_anki_media
from tts import token_voices
from voice_settings import AudioWorker, VoiceSettingsDialog
from widgets import AutoFitLabel, FieldView, primary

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
_NOT_SHOWN = "not shown on any card"
# The chosen Glosbe picture in field HTML. Pictures inside a typed card's text
# (dict_anki_pic_…) are content and never swapped.
_GLOSBE_IMG_RE = re.compile(r'<img\b[^>]*\bsrc="dict_anki_glosbe_img_[^"]*"[^>]*>')


class _SourceEdit(QPlainTextEdit):
    """A field's HTML tab. A tab widget is as tall as its tallest page's size hint
    (size policies aside), so this one asks for no height: the preview sets the
    row's height and the source scrolls within it."""
    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), 0)

    def minimumSizeHint(self) -> QSize:
        return QSize(super().minimumSizeHint().width(), 0)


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


# ── Preview Dialog ────────────────────────────────────────────────────────────

class PreviewDialog(QDialog):
    """A row per field: its name and template, an Edit / Preview tab (the HTML
    rendered, selectable and editable) and an HTML tab (its source). Add sends
    exactly what they hold. Settings picks each spoken token's voice and speed,
    kept in `config` ("tts") and saved when the dialog has the app's config.
    A typed card's `card["media"]` (Insert form) are the pictures inside its
    text: shown, and stored on Add if still in a field."""
    def __init__(self, card: dict, images: list[dict], deck: str, model: str,
                 templates: dict[str, str], hidden_fields=(), card_templates=None,
                 config: dict | None = None, parent=None):
        super().__init__(parent)
        self.card          = card
        self.images        = images
        self.deck          = deck
        self.model         = model
        self.templates     = {field: t for field, t in templates.items() if t.strip()}   # "" = skip
        self.hidden_fields = set(hidden_fields)   # fields no card template displays
        self.card_templates = card_templates or {}  # the note type's, for the card's field order
        self._persist      = config is not None     # Settings saves the app's config
        self.config        = config if config is not None else {}
        self._voices       = token_voices(self.config.get("tts", {}), SPOKEN)   # token → (voice, speed)

        self._requests = self._clip_requests()        # (voice, text, speed) of each clip
        self._clips:     dict[tuple[str, str, int], bytes] = {}
        # Clip names don't depend on the audio: [sound:…] tags are there from the start.
        self._sounds = {request: audio_filename(*request) for request in self._requests}
        self._images:    dict[str, QImage] = {}   # picture name → image, for every view
        # Pictures inside a typed card's text (the Insert form's rich text): name → bytes.
        self._media: dict[str, bytes] = dict(card.get("media") or {})
        for name, data in self._media.items():
            image = QImage.fromData(data)
            if not image.isNull():
                self._images[name] = image
        self._views:     dict[str, FieldView] = {}       # Edit / Preview tab of each field
        self._sources:   dict[str, QPlainTextEdit] = {}  # HTML tab of each field
        self._dirty:     set[str] = set()         # fields the user edited
        self._tmp_audio: dict[str, str] = {}      # clip file name → temporary file
        self._audio_failed = False
        self._autoplay = False
        self._img_data:   list[bytes | None] = [None] * len(images)
        self._img_btns:   list[QToolButton]  = []
        self._thumb_worker: ThumbnailLoader | None = None
        self._audio_worker: AudioWorker     | None = None

        self._player = QMediaPlayer()
        self._aout   = QAudioOutput()
        self._player.setAudioOutput(self._aout)

        self._build_ui()
        self._size_to_screen()
        self._refresh_preview()
        self._start_workers()

    # ── construction ──────────────────────────────────────────────────────

    def _build_ui(self):
        self.setWindowTitle("Preview & Add")
        self.setMinimumSize(520, 500)

        vbox = QVBoxLayout(self)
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

            self._img_caption = QLabel("No image selected")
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
        self._regen_btn.setToolTip("Generate the audio again")
        self._regen_btn.setEnabled(False)
        self._regen_btn.clicked.connect(self._on_regenerate)
        self._settings_btn = QPushButton("⚙  Settings")
        self._settings_btn.setMinimumHeight(30)
        self._settings_btn.setToolTip("Choose and preview the voice for each kind of content")
        self._settings_btn.clicked.connect(self._on_settings)
        self._audio_lbl = QLabel("Generating audio…" if self._requests
                                 else "No @Audio in Field Mapping")
        self._audio_lbl.setStyleSheet("color: #888; font-size: 11px;")
        audio_row.addWidget(self._play_btn)
        audio_row.addSpacing(6)
        audio_row.addWidget(self._regen_btn)
        audio_row.addSpacing(6)
        audio_row.addWidget(self._settings_btn)
        audio_row.addSpacing(8)
        audio_row.addWidget(self._audio_lbl)
        audio_row.addStretch()
        vbox.addLayout(audio_row)

        # ── Card / field preview: a row per field, as before the HTML preview ──
        prev_box  = QGroupBox("Card Preview")
        prev_vbox = QVBoxLayout(prev_box)
        prev_vbox.setContentsMargins(12, 10, 12, 10)
        prev_vbox.setSpacing(8)
        form_widget = QWidget()
        field_form = QFormLayout(form_widget)
        field_form.setSpacing(8)
        field_form.setContentsMargins(0, 0, 6, 0)
        for field in [field for group in self._card_order() for field in group]:
            field_form.addRow(self._field_label(field), self._field_tabs(field))
        self._fields_scroll = QScrollArea()
        self._fields_scroll.setWidgetResizable(True)
        self._fields_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._fields_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._fields_scroll.setMinimumHeight(160)
        self._fields_scroll.setWidget(form_widget)
        prev_vbox.addWidget(self._fields_scroll)
        note = QLabel("Preview approximates field content; Anki note templates control final card layout.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #888; font-size: 11px;")
        prev_vbox.addWidget(note)
        vbox.addWidget(prev_box, 1)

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
        vbox.addLayout(bot)

    def _clip_requests(self) -> list[tuple[str, str, int]]:
        """Every clip the templates need, in their voices; the word's pronunciation
        first: it is generated first and plays by itself."""
        word = clip_request(self.card, "German word", self._voices)
        return sorted(dict.fromkeys(request for template in self.templates.values()
                                    for request in field_audio(template, self.card, self._voices)),
                      key=lambda request: request != word)

    def _card_order(self) -> tuple[list[str], list[str], list[str], list[str]]:
        """Fields on the first card's front, those its back adds, those only other
        cards show, and those no card shows."""
        front_names, back_names = card_sides(self.card_templates)
        shown = [field for field in self.templates if field not in self.hidden_fields]
        front = [field for name in front_names for field in shown if field.casefold() == name]
        back = [field for name in back_names for field in shown if field.casefold() == name]
        other = [field for field in shown if field not in front and field not in back]
        return front, back, other, [field for field in self.templates if field in self.hidden_fields]

    def _field_label(self, field: str) -> QLabel:
        """Field name in bold, its template below (and a note if no card shows it)."""
        text = f"<b>{escape(field)}</b><br><small>{escape(self.templates[field]).replace(chr(10), '<br>')}</small>"
        if field in self.hidden_fields:
            text += f'<br><small style="color:#b86e00">{_NOT_SHOWN}</small>'
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.setMaximumWidth(170)
        return label

    def _field_tabs(self, field: str) -> QTabWidget:
        """Edit / Preview (the HTML rendered, editable) and HTML (its source), kept in step."""
        view = FieldView(self._images)
        view.setToolTip("Edit text directly; ▸ opens collapsed sections. The HTML tab edits the source.")
        view.sound_clicked.connect(self._play)
        view.edited.connect(lambda html, name=field: self._on_preview_edited(name, html))
        source = _SourceEdit()
        source.setTabChangesFocus(True)
        source.textChanged.connect(lambda name=field: self._on_source_edited(name))
        tabs = QTabWidget()
        # As tall as the preview's content: spare room in the scroll area stays below the rows.
        tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tabs.addTab(view, "Edit / Preview")
        tabs.addTab(source, "HTML")
        # Room to edit the source while its tab is open, like the old fixed-height tabs.
        tabs.currentChanged.connect(lambda index, t=tabs: t.setMinimumHeight(210 if index == 1 else 0))
        self._views[field] = view
        self._sources[field] = source
        return tabs

    def _show(self, field: str, html: str, record: bool = False):
        """Field HTML into both tabs; `record` keeps it undoable."""
        self._views[field].set_content(html, record=record)
        self._set_source(field, html, record)

    def _set_source(self, field: str, html: str, record: bool = True):
        source = self._sources[field]
        if source.toPlainText() == html:
            return
        source.blockSignals(True)
        if record:   # one undoable step in the HTML tab
            cursor = source.textCursor()
            cursor.select(cursor.SelectionType.Document)
            cursor.insertText(html)
        else:
            source.setPlainText(html)
        source.blockSignals(False)

    def _on_preview_edited(self, field: str, html: str):
        self._dirty.add(field)
        self._set_source(field, html)

    def _on_source_edited(self, field: str):
        self._dirty.add(field)
        self._views[field].set_content(self._sources[field].toPlainText(), record=True)

    def _size_to_screen(self):
        avail = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        self.resize(min(max(self.sizeHint().width(), 680), int(avail.width() * 0.9)),
                    min(max(self.sizeHint().height(), int(avail.height() * 0.8)), avail.height()))

    # ── Workers ───────────────────────────────────────────────────────────

    def _start_workers(self):
        if self.images:
            self._thumb_worker = ThumbnailLoader(self.images)
            self._thumb_worker.ready.connect(self._on_thumbnail)
            self._thumb_worker.start()
        if self._requests:
            self._start_audio_worker()

    def _start_audio_worker(self, requests: list[tuple[str, str, int]] | None = None):
        """Clips for `requests` (all the card's by default), in the chosen voices."""
        self._stop_audio_worker()
        self._regen_btn.setEnabled(False)
        self._audio_failed = False
        self._autoplay = True
        self._audio_worker = AudioWorker(self._requests if requests is None else requests)
        self._audio_worker.ready.connect(self._on_audio_ready)
        self._audio_worker.error.connect(self._on_audio_error)
        self._audio_worker.progress.connect(self._on_audio_progress)
        self._audio_worker.finished.connect(self._on_audio_done)
        self._audio_worker.start()

    def _stop_audio_worker(self):
        """A run still making clips stops; what it sends next is not wanted."""
        worker = self._audio_worker
        if worker is None:
            return
        for signal in (worker.ready, worker.error, worker.progress, worker.finished):
            try:
                signal.disconnect()
            except TypeError:   # nothing connected
                pass
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait()

    def _on_thumbnail(self, idx: int, px: QPixmap, data: bytes):
        if idx < len(self._img_btns):
            self._img_data[idx] = data
            btn = self._img_btns[idx]
            btn.setText("")
            scaled = px.scaled(124, 96, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
            btn.setIcon(QIcon(scaled))
            btn.setIconSize(QSize(124, 96))
            image = QImage.fromData(data)
            if not image.isNull():
                self._images[self._img_name(idx)] = image
                for view in self._views.values():
                    view.image_arrived(self._img_name(idx))

    def _on_img_clicked(self, idx: int):
        self._img_caption.setText(self.images[idx].get("description", "")
                                  if idx < len(self.images) else "No image selected")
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

    def _on_audio_ready(self, voice: str, text: str, speed: int, data: bytes):
        self._clips[(voice, text, speed)] = data
        self._play_btn.setEnabled(True)
        if self._autoplay:   # the first clip of each run plays by itself
            self._autoplay = False
            self._on_play()

    def _on_audio_error(self, msg: str):
        self._audio_failed = True
        self._audio_lbl.setText(f"⚠  {msg}")
        self._audio_lbl.setToolTip("Regenerate tries again; Settings picks another voice")
        self._audio_lbl.setStyleSheet("color: #f48771; font-size: 11px;")

    def _on_audio_progress(self, voice: str, percent: int):
        if not self._audio_failed:
            self._audio_lbl.setText(f"Downloading the Piper voice (once)… {percent}%")

    def _on_audio_done(self):
        self._regen_btn.setEnabled(True)
        self._add_btn.setEnabled(True)
        if self._audio_failed:
            return
        names = [audio_filename(*request) for request in self._requests if request in self._clips]
        self._audio_lbl.setText(f"✓  {names[0]}" if len(names) == 1 else f"✓  {len(names)} audio clips")
        self._audio_lbl.setToolTip("\n".join(names))
        self._audio_lbl.setStyleSheet("color: #888; font-size: 11px;")

    def _on_regenerate(self):
        self._discard_tmp_audio()
        self._clips.clear()
        self._play_btn.setEnabled(False)
        self._add_btn.setEnabled(False)  # re-enabled once the new audio arrives
        self._audio_lbl.setText("Generating audio…")
        self._audio_lbl.setStyleSheet("color: #888; font-size: 11px;")
        self._start_audio_worker()

    def _on_settings(self):
        """Voices for the spoken tokens. Saved ones stay chosen until changed; the
        card's clips in a new voice are made, or taken from the previews heard."""
        # The card's clips so far: ▶ Preview of a voice the card has plays it without a new call.
        dialog = VoiceSettingsDialog(self.card, self.config.get("tts", {}), clips=self._clips, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self.config["tts"] = dialog.settings()
        if self._persist:
            save_config(self.config)
        self._set_voices(token_voices(self.config["tts"], SPOKEN), dialog.clips)

    def _set_voices(self, voices: dict[str, tuple[str, int]], previews: dict[tuple[str, str, int], bytes]):
        renames = {}   # sound tag → the tag of the same content in its new voice
        for token in SPOKEN:
            old, new = clip_request(self.card, token, self._voices), clip_request(self.card, token, voices)
            if old != new and old[1]:
                renames[f"[sound:{audio_filename(*old)}]"] = f"[sound:{audio_filename(*new)}]"
        if not renames:
            self._voices = voices
            return
        self._stop_audio_worker()
        self._voices = voices
        self._requests = self._clip_requests()
        self._sounds = {request: audio_filename(*request) for request in self._requests}
        self._clips = {request: data for request, data in {**self._clips, **previews}.items()
                       if request in self._sounds}
        for field, view in self._views.items():
            if field not in self._dirty:
                self._show(field, self._rendered(field))
                continue
            html = view.html()
            for old, new in renames.items():
                html = html.replace(old, new)
            if html != view.html():
                self._show(field, html, record=True)
        missing = [request for request in self._requests if request not in self._clips]
        self._play_btn.setEnabled(bool(self._clips))
        if missing:
            self._add_btn.setEnabled(False)   # re-enabled once the new audio arrives
            self._audio_lbl.setText("Generating audio…")
            self._audio_lbl.setStyleSheet("color: #888; font-size: 11px;")
            self._start_audio_worker(missing)
        else:
            self._audio_failed = False
            self._on_audio_done()

    # ── Audio playback ────────────────────────────────────────────────────

    def _on_play(self):
        """The first clip of the note."""
        for request in self._requests:
            if request in self._clips:
                self._play(audio_filename(*request))
                return

    def _play(self, filename: str):
        data = next((data for request, data in self._clips.items()
                     if audio_filename(*request) == filename), None)
        if data is None:
            return
        if filename not in self._tmp_audio:
            fd, path = tempfile.mkstemp(suffix=os.path.splitext(filename)[1])
            os.write(fd, data)
            os.close(fd)
            self._tmp_audio[filename] = path
        self._player.setSource(QUrl.fromLocalFile(self._tmp_audio[filename]))
        self._player.play()

    def _discard_tmp_audio(self):
        self._player.stop()
        self._player.setSource(QUrl())  # release the file handle before deleting
        for path in self._tmp_audio.values():
            try:
                os.unlink(path)
            except OSError:
                pass
        self._tmp_audio.clear()

    # ── Fields ────────────────────────────────────────────────────────────

    def _selected_img_idx(self) -> int | None:
        if not self.images or not hasattr(self, "_img_group"):
            return None
        cid = self._img_group.checkedId()
        return cid if 0 <= cid < len(self.images) else None

    def _img_name(self, idx: int) -> str:
        return f"dict_anki_glosbe_img_{self.images[idx]['id']}.jpg"

    def _img_ref(self) -> str:
        idx = self._selected_img_idx()
        return "" if idx is None else f'<img src="{self._img_name(idx)}">'

    def fields(self) -> dict[str, str]:
        """Field HTML: what the preview shows, edits included, is what Add sends."""
        return {field: self._views[field].html() for field in self.templates}

    def _rendered(self, field: str) -> str:
        return render_field(self.templates[field], self.card, self._img_ref(), self._sounds, self._voices)

    def _refresh_preview(self):
        """Fields from their templates; an edited field keeps the user's text and
        only gets the newly chosen picture."""
        image = self._img_ref()
        for field, view in self._views.items():
            if field not in self._dirty:
                self._show(field, self._rendered(field))
                continue
            wants_image = ("token", "Image") in parse_template(self.templates[field])
            html = view.html()
            if _GLOSBE_IMG_RE.search(html):
                html = _GLOSBE_IMG_RE.sub(lambda _m: image, html, count=1)
                html = _GLOSBE_IMG_RE.sub("", html)
            elif wants_image and image and html:
                html = self._insert_image(html, image)
            self._show(field, html, record=True)

    @staticmethod
    def _insert_image(html: str, image: str) -> str:
        """The picture at the end of an edited field, before the [+] link that stays last."""
        soup = BeautifulSoup(html, "html.parser")
        wrapper = soup.find()
        picture = BeautifulSoup(image, "html.parser").img
        link = wrapper.find("a", href=re.compile(r"^https://glosbe\.com"))
        if link is None:
            wrapper.append(picture)
        else:
            while link.parent is not wrapper:
                link = link.parent
            link.insert_before(picture)
        return str(soup)

    def _payload(self) -> dict[str, str]:
        """fields(), minus [sound:…] tags whose clip isn't there (failed or still generating)."""
        fields = self.fields()
        for request, name in self._sounds.items():
            if request not in self._clips:
                fields = {field: html.replace(f"[sound:{name}]", "") for field, html in fields.items()}
        return fields

    # ── Add ───────────────────────────────────────────────────────────────

    def _on_add(self):
        self._add_btn.setEnabled(False)
        self._status_lbl.setText("Adding…")
        QApplication.processEvents()
        fields = self._payload()
        content = "".join(fields.values())
        try:
            idx = self._selected_img_idx()
            if idx is not None and self._img_name(idx) in content:
                raw = self._img_data[idx]
                if raw is None:   # thumbnail not loaded yet
                    import requests as _r
                    try:
                        raw = _r.get(self.images[idx]["url"], timeout=5,
                                     headers={"User-Agent": "glosbe-anki/1.0"}).content
                    except Exception:
                        raw = None
                if not raw:
                    raise RuntimeError("Couldn't download the image — choose it again or No image")
                store_anki_media(self._img_name(idx), raw)
            for name, data in self._media.items():
                if name in content:   # still in a field after edits
                    store_anki_media(name, data)
            for request, data in self._clips.items():
                if audio_filename(*request) in content:
                    store_anki_media(audio_filename(*request), data)
            # AnkiConnect stores field HTML verbatim; never escape the payload.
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
        self._stop_audio_worker()
        worker = self._thumb_worker
        if worker and worker.isRunning():
            worker.requestInterruption()
            worker.quit()
            worker.wait()
        self._discard_tmp_audio()
        super().done(result)
