"""Offline check: QT_QPA_PLATFORM=offscreen venv/bin/python test_glosbe.py"""
import base64
import hashlib
import io
import os
import pathlib
import re
import tempfile
from types import SimpleNamespace
from unittest.mock import patch, call
from urllib.parse import urlparse

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import requests
from bs4 import BeautifulSoup
from PyQt6.QtCore import Qt, QEvent, QMimeData, QPoint, QPointF, QUrl, QBuffer, QIODevice
from PyQt6.QtGui import QColor, QContextMenuEvent, QImage, QMouseEvent, QPixmap, QTextCharFormat, QTextCursor, QTextDocument
from PyQt6.QtMultimedia import QMediaPlayer
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFormLayout, QLabel, QLineEdit, QMenu, QPlainTextEdit, QStyle, QStyleOptionViewItem, QTabWidget,
)
from PyQt6.QtTest import QTest

import app
import cards
import glosbe
import insert_form
import integrations
import preview as preview_module
import rich_text
import tts
import voice_settings
import widgets


HTML = """
<section>
  <div class="phrase__translation__summary" data-fragment-url="/de/en/Eingang/fragment/details?phraseIndex=0&amp;translationIndex=-1">
    <span data-fragment-close-on-click="true">Eingang</span>
    <span class="text-xxs"><span>noun</span><span>masculine</span></span>
  </div>
  <div><div>
    <div><h2>German-English dictionary</h2></div>
    <ul>
      <li data-element="translation">
        <div><h3>entrance</h3><span><span>noun</span></span></div>
        <p class="translation__definition"><span>The place of entering, as a gate or doorway</span><span> [..]</span></p>
        <div class="translation__example">
          <p lang="de">Sie hat einen jungen Mann am <strong>Eingang</strong> gesehen.</p>
          <p>She saw a young man at the <strong>entrance</strong>.</p>
        </div>
        <aside>en.wiktionary.org</aside>
      </li>
      <li data-element="translation">
        <div><h3>entry</h3><span><span>noun</span></span></div>
        <p class="translation__definition">doorway that provides a means of entering a building [..]</p>
        <div class="translation__example"><p lang="de">Der Eingang ist offen.</p><p>The entry is open.</p></div>
      </li>
      <li data-element="translation"><div><h3>access</h3></div></li>
      <li data-element="translation"><aside>missing title</aside></li>
    </ul>
    <ul id="less-frequent-translations-container-0"><li>doorway</li></ul>
  </div></div>
</section>
<section id="translation_automatic"><h3>automatic translation</h3></section>
<section><div><div>
  <div><h2>German-English dictionary</h2></div>
  <li data-element="translation"><h3>alternative spelling result</h3></li>
</div></div></section>
<div data-testid="translation-images">
  <button data-image-id="332082" data-caption="entrance"><img src="/fb_img/entrance.jpg" alt="Eingang"></button>
  <button data-image-id="../bad"><img src="/fb_img/bad.jpg"></button>
  <button data-image-id="2"><img src="https://example.org/image.jpg"></button>
</div>
"""
GRAMMAR = """
<ul class="grammar-tables"><li>(Noun) declension of Eingang
<table><tbody>
<tr><th></th><th colspan="3">singular</th><th colspan="2">plural</th></tr>
<tr><th>m. gender</th><th>indef.</th><th>def.</th><th>noun</th><th>def.</th><th>noun</th></tr>
<tr><th>nominative</th><td>ein</td><td>der</td><td>Eingang</td><td>die</td><td>Eingänge</td></tr>
<tr><th>genitive</th><td>eines</td><td>des</td><td>Einganges, Eingangs</td><td>der</td><td>Eingänge</td></tr>
<tr><th>dative</th><td>einem</td><td>dem</td><td>Eingang</td><td>den</td><td>Eingängen</td></tr>
<tr><th>accusative</th><td>einen</td><td>den</td><td>Eingang</td><td>die</td><td>Eingänge</td></tr>
</tbody></table></li></ul>
<script>malicious()</script>
"""
CONTENT = ("entrance noun\n"
           "The place of entering, as a gate or doorway\n"
           "Sie hat einen jungen Mann am Eingang gesehen.\n"
           "She saw a young man at the entrance.")
# Goethe Vocab List's real templates never display {{picture}}.
GOETHE = {"Card 1": {"Front": '<div id="de_word">{{de_word}}</div>{{#de_sentence}}<i>{{de_sentence}}</i>'
                              "{{/de_sentence}}{{de_audio}}",
                     "Back": "{{FrontSide}}<hr id=answer>{{en_word}}{{#en_sentence}}<i>{{ text:en_sentence }}</i>"
                             "{{/en_sentence}}{{#en_note}}{{/en_note}}"}}


def fake_anki(fields, card_templates):
    """Read-only AnkiConnect answers for one note type."""
    return lambda action, **params: {"modelFieldNames": fields, "modelTemplates": card_templates}[action]


def shown_images(view) -> list[str]:
    """Pictures in a preview field's document."""
    names, block = [], view.document().begin()
    while block.isValid():
        fragments = block.begin()
        while not fragments.atEnd():
            char_format = fragments.fragment().charFormat()
            if char_format.isImageFormat():
                names.append(char_format.toImageFormat().name())
            fragments += 1
        block = block.next()
    return names


def utf16(text: str, end: int) -> int:
    """Qt's cursor position for text[:end] (🔊 is two UTF-16 units)."""
    return len(text[:end].encode("utf-16-le")) // 2


class _Download:
    """A streamed requests response."""
    def __init__(self, body: bytes):
        self.body, self.headers = body, {"content-length": str(len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, size):
        return (self.body[i:i + size] for i in range(0, len(self.body), size))


def check_engines():
    """Each engine's request, mocked: no voice service is called."""
    with patch("gtts.gTTS") as gtts:
        gtts.return_value.write_to_fp.side_effect = lambda fp: fp.write(b"mp3")
        assert tts.synthesize("google/en-co.uk", "der Eingang | die Eingänge") == b"mp3"
        tts.synthesize("google/de", "Eingang", 50)
    assert gtts.call_args_list[0].kwargs == {"text": "der Eingang, die Eingänge", "lang": "en", "tld": "co.uk",
                                             "slow": False}
    assert gtts.call_args.kwargs["slow"] is True   # Google's only other speed

    class Communicate:   # edge-tts streams audio and word-boundary chunks
        def __init__(self, text, voice, rate="+0%"):
            sent.append((text, voice, rate))

        async def stream(self):
            yield {"type": "audio", "data": b"ID3"}
            yield {"type": "WordBoundary"}
            yield {"type": "audio", "data": b"mp3"}

    sent = []
    with patch("edge_tts.Communicate", Communicate):
        assert tts.synthesize("edge/de-DE-TanjaNeural", "Eingang") == b"ID3mp3"
        tts.synthesize("edge/de-DE-TanjaNeural", "Eingang", 80)
        tts.synthesize("edge/de-DE-TanjaNeural", "Eingang", 150)
    assert sent == [("Eingang", "de-DE-TanjaNeural", "+0%"), ("Eingang", "de-DE-TanjaNeural", "-20%"),
                    ("Eingang", "de-DE-TanjaNeural", "+50%")]
    with patch("edge_tts.Communicate", side_effect=RuntimeError("No audio was received.\nmore")):
        try:
            tts.synthesize("edge/de-DE-TanjaNeural", "Eingang")
            raise AssertionError("no error")
        except tts.TTSError as exc:
            assert str(exc) == "Microsoft Edge failed: No audio was received."
    # Speeds each engine offers; Edge's German voices are Germany's (user request: no
    # Austrian or Swiss voices); no Azure (user request).
    assert tts.speeds("google") == [(100, "Normal"), (50, "Slow")]
    steps = [50, 60, 70, 80, 90, 100, 110, 125, 150, 175, 200]
    assert [s for s, _ in tts.speeds("edge")] == steps == [s for s, _ in tts.speeds("piper")]
    assert dict(tts.speeds("edge"))[100] == "1× (normal)" and dict(tts.speeds("piper"))[125] == "1.25×"
    # Only voices Edge really has: unlisted ones come back as Tanja or Christoph.
    assert [v.name for v in tts.engine_voices("edge", "de")] == ["de-DE-TanjaNeural", "de-DE-ChristophNeural"]
    assert list(tts.ENGINES) == ["google", "edge", "piper"] and not any(v.startswith("azure/") for v in tts.VOICES)

    lengths = []

    class Voice:
        config = SimpleNamespace(length_scale=1.0)

        def synthesize_wav(self, text, wav, syn_config=None):
            lengths.append(syn_config.length_scale)
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(22050)
            wav.writeframes(b"\0\0" * 8)

    with tempfile.TemporaryDirectory() as tmp, patch.object(tts, "voice_dir", return_value=pathlib.Path(tmp)), \
            patch.dict(tts._piper_loaded, clear=True):
        urls, seen = [], []
        with patch.object(tts.requests, "get", side_effect=lambda url, **kw: urls.append(url) or _Download(
                b"{}" if url.endswith(".json") else b"onnx" * 50000)):
            try:   # cancelled: no voice is left behind
                tts.synthesize("piper/de_DE-thorsten-high", "Eingang", cancelled=lambda: True)
                raise AssertionError("no error")
            except tts.TTSError as exc:
                assert str(exc) == "Piper (offline): download cancelled"
            assert not tts.piper_downloaded("de_DE-thorsten-high") and os.listdir(tmp) == []
            urls.clear()
            with patch("piper_tts.PiperVoice.load", return_value=Voice()) as load:
                audio = tts.synthesize("piper/de_DE-thorsten-high", "Eingang", progress=seen.append)
                assert tts.synthesize("piper/de_DE-thorsten-high", "Tür", 50).startswith(b"RIFF")
        base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high"
        assert urls == [base + ".onnx.json", base + ".onnx"]   # downloaded once, then loaded once
        assert load.call_count == 1 and load.call_args.args[0] == pathlib.Path(tmp) / "de_DE-thorsten-high.onnx"
        assert audio.startswith(b"RIFF") and seen[-1] == 1.0 and len(seen) > 1
        assert lengths == [1.0, 2.0]   # half speed: twice as long
        assert sorted(os.listdir(tmp)) == ["de_DE-thorsten-high.onnx", "de_DE-thorsten-high.onnx.json"]
    try:
        tts.synthesize("piper/nobody", "x")
        raise AssertionError("no error")
    except tts.TTSError as exc:
        assert "Unknown voice" in str(exc)
    saved = {"voices": {"German word": "edge/de-DE-TanjaNeural", "English word": "google/de",
                        "German Sentence": "azure/de-DE-TanjaNeural", "English Sentence": "google/en"},
             "speeds": {"German word": 80, "English Sentence": 80}}
    assert tts.token_voices(saved, cards.SPOKEN) == {   # unknown voices and the other language's drop out;
        "German word": ("edge/de-DE-TanjaNeural", 80), "English Sentence": ("google/en", 100)}   # 0.8×: not Google's
    assert all(tts.engine_voices(engine, language) for engine in tts.ENGINES for language in ("de", "en"))


def check_voice_settings(qt, card, spoken):
    """Settings beside Regenerate: a voice and speed per spoken token, saved in the
    app's config until changed. Only the chosen voices are generated; the Settings
    dialog calls a voice service only for ▶ Preview. Nothing is played aloud here."""
    made = []

    def synthesize(voice, text, speed=100, progress=None, cancelled=None):
        made.append((voice, text, speed))
        return b"RIFF" if voice.startswith("piper/") else b"ID3"

    config = {"deck": "Test", "tts": {"voices": {"German word": "edge/de-DE-TanjaNeural",
                                                 "English word": "edge/de-DE-TanjaNeural",   # German: ignored
                                                 "German Sentence": "gone/voice"},
                                      "speeds": {"German word": 80}}}
    templates = {"Front": "@German word @Audio", "Back": "@English word @Audio"}
    with patch.object(voice_settings, "synthesize", side_effect=synthesize), \
            patch.object(QMediaPlayer, "play"), patch.object(QMediaPlayer, "setSource"):
        chosen = app.PreviewDialog(card, [], "Test", "Basic", templates, config=config)
        chosen._audio_worker.wait()
        qt.processEvents()
    tanja = cards.audio_filename("edge/de-DE-TanjaNeural", spoken, 80)
    assert tanja != cards.audio_filename("edge/de-DE-TanjaNeural", spoken) and tanja.startswith("edge-")
    assert chosen._voices == {"German word": ("edge/de-DE-TanjaNeural", 80)}
    assert made == [("edge/de-DE-TanjaNeural", spoken, 80), ("google/en", "entrance, entry", 100)]   # chosen only
    assert f"[sound:{tanja}]" in chosen.fields()["Front"]
    assert chosen._settings_btn.text() == "⚙  Settings"
    chosen.show()
    qt.processEvents()
    regen, settings = chosen._regen_btn.geometry(), chosen._settings_btn.geometry()
    assert settings.left() > regen.right() and settings.center().y() == regen.center().y()   # beside Regenerate

    made.clear()
    with patch.object(voice_settings, "synthesize", side_effect=synthesize), \
            patch.object(QMediaPlayer, "play") as play, patch.object(QMediaPlayer, "setSource"):
        has =voice_settings.VoiceSettingsDialog(card, config["tts"], clips=chosen._clips, parent=chosen)
        has._rows["German word"][3].click()   # the card has this clip: played, not made again
        has.reject()
    assert made == [] and play.call_count == 1
    dialog = voice_settings.VoiceSettingsDialog(card, config["tts"], parent=chosen)
    dialog.show()
    qt.processEvents()
    assert made == []   # opening Settings generates nothing
    assert dialog.voices() == {"German word": ("edge/de-DE-TanjaNeural", 80), "German Sentence": ("google/de", 100),
                               "English word": ("google/en", 100), "English Sentence": ("google/en", 100)}
    assert [dialog._rows[t][0].currentText() for t in cards.SPOKEN] == ["Microsoft Edge", "Google", "Google", "Google"]
    engine, voice, speed, button = dialog._rows["German word"]
    assert speed.currentText() == "0.8×" and speed.count() == 11
    google_speed = dialog._rows["English word"][2]
    assert [google_speed.itemText(i) for i in range(google_speed.count())] == ["Normal", "Slow"]
    assert [engine.itemData(i) for i in range(engine.count())] == ["google", "edge", "piper"]   # no Azure
    with tempfile.TemporaryDirectory() as tmp, patch.object(tts, "voice_dir", return_value=pathlib.Path(tmp)):
        engine.setCurrentIndex(engine.findData("piper"))
        assert voice.currentData() == "piper/de_DE-thorsten-high" and voice.currentText().endswith("114 MB download")
        assert all(voice.itemData(i).startswith("piper/de_") for i in range(voice.count()))   # German voices only
        assert speed.currentData() == 80   # the speed carries over where the engine has it
        engine.setCurrentIndex(engine.findData("google"))
        assert speed.currentText() == "Normal"   # Google: the nearest it has
        engine.setCurrentIndex(engine.findData("piper"))
        speed.setCurrentIndex(speed.findData(50))
        with patch.object(voice_settings, "synthesize", side_effect=synthesize), \
                patch.object(QMediaPlayer, "play") as play, patch.object(QMediaPlayer, "setSource") as source:
            button.click()
            assert not button.isEnabled()   # one preview at a time
            dialog._worker.wait()
            qt.processEvents()
            button.click()   # again: played from memory
        assert made == [("piper/de_DE-thorsten-high", spoken, 50)] and play.call_count == 2   # the card's own text
        assert dialog.clips == {("piper/de_DE-thorsten-high", spoken, 50): b"RIFF"} and button.isEnabled()
        path = pathlib.Path(source.call_args.args[0].toLocalFile())
        assert path.suffix == ".wav" and path.read_bytes() == b"RIFF"
        assert dialog._status.text() == "▶  Piper (offline) — Thorsten · male · high quality · 0.5×"
        with patch.object(voice_settings, "synthesize", side_effect=tts.TTSError("Piper (offline): offline")):
            dialog._rows["German Sentence"][3].click()
            dialog._worker.wait()
            qt.processEvents()
        assert dialog._status.text() == "⚠  Piper (offline): offline"
        assert dialog.sample("English Sentence") == "She saw a young man at the entrance. The entry is open."
        assert dialog.settings()["voices"]["German word"] == "piper/de_DE-thorsten-high"
        assert dialog.settings()["speeds"] == {"German word": 50, "German Sentence": 100, "English word": 100,
                                               "English Sentence": 100}
        dialog.reject()
    assert not path.exists()   # preview files go when the dialog closes
    assert config["tts"]["voices"]["German word"] == "edge/de-DE-TanjaNeural"   # Cancel keeps the saved voices

    # Save: kept in config and saved; the card's clips change voice. An edited field
    # keeps its edits with the new clip's tag; a preview heard is the card's clip.
    class Picked(voice_settings.VoiceSettingsDialog):
        def exec(self):
            engine, voice, speed, _button = self._rows["German word"]
            engine.setCurrentIndex(engine.findData("piper"))   # 0.8× carries over
            self.clips[(voice.currentData(), spoken, speed.currentData())] = b"RIFF"   # as ▶ Preview leaves it
            return QDialog.DialogCode.Accepted

    source = chosen._sources["Front"]
    source.setPlainText(source.toPlainText().replace("[sound:", "mine [sound:"))
    assert chosen._dirty == {"Front"}
    thorsten = cards.audio_filename("piper/de_DE-thorsten-high", spoken, 80)
    with patch.object(preview_module, "VoiceSettingsDialog", Picked), \
            patch.object(preview_module, "save_config") as save, \
            patch.object(chosen, "_start_audio_worker") as start:
        chosen._on_settings()
    start.assert_not_called()   # nothing left to generate
    assert save.call_args.args[0] is config and config["deck"] == "Test"
    assert config["tts"]["voices"]["German word"] == "piper/de_DE-thorsten-high"
    assert config["tts"]["speeds"]["German word"] == 80
    assert chosen._requests == [("piper/de_DE-thorsten-high", spoken, 80), ("google/en", "entrance, entry", 100)]
    front = chosen.fields()["Front"]
    assert f"mine [sound:{thorsten}]" in front and tanja not in front and chosen._sources["Front"].toPlainText() == front
    assert chosen._add_btn.isEnabled() and chosen._play_btn.isEnabled()
    with patch.object(preview_module, "anki", return_value=1), \
            patch.object(preview_module, "store_anki_media") as store:
        chosen._on_add()
    assert {c.args[0]: c.args[1] for c in store.call_args_list} == {
        thorsten: b"RIFF", cards.audio_filename("google/en", "entrance, entry"): b"ID3"}
    # Reopened, the preview uses the saved voice; Settings shows it.
    with patch.object(app.PreviewDialog, "_start_workers"):
        again = app.PreviewDialog(card, [], "Test", "Basic", templates, config=config)
    assert again._requests[0] == ("piper/de_DE-thorsten-high", spoken, 80)
    assert voice_settings.VoiceSettingsDialog(card, config["tts"]).voices()["German word"] == (
        "piper/de_DE-thorsten-high", 80)

    # A clip in a voice not heard yet is generated, and only that one.
    class Edge(voice_settings.VoiceSettingsDialog):
        def exec(self):
            engine = self._rows["English word"][0]
            engine.setCurrentIndex(engine.findData("edge"))
            return QDialog.DialogCode.Accepted

    again._clips[again._requests[0]] = b"RIFF"
    with patch.object(preview_module, "VoiceSettingsDialog", Edge), patch.object(preview_module, "save_config"), \
            patch.object(again, "_start_audio_worker") as start:
        again._on_settings()
    start.assert_called_once_with([("edge/en-US-AvaNeural", "entrance, entry", 100)])
    assert not again._add_btn.isEnabled() and again._audio_lbl.text() == "Generating audio…"
    again.close()


def _png(color: str = "blue", width: int = 40, height: int = 30) -> tuple[bytes, QImage]:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data()), image


def _mime(html=None, text=None, image=None, urls=None) -> QMimeData:
    mime = QMimeData()
    if html is not None:
        mime.setHtml(html)
    if text is not None:
        mime.setText(text)
    if image is not None:
        mime.setImageData(image)
    if urls:
        mime.setUrls(urls)
    return mime


class _PictureDownload:
    """A picture's download response."""
    def __init__(self, data: bytes):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, size):
        yield self.data


def _select_words(editor, start: int, count: int):
    cursor = editor.textCursor()
    cursor.setPosition(start)
    cursor.movePosition(QTextCursor.MoveOperation.NextWord, QTextCursor.MoveMode.KeepAnchor, count)
    editor.setTextCursor(cursor)


def check_insert(qt):
    """Insert (user request): a form with an input for each @variable the Field
    Mapping uses, none for @Audio; @Image is rich text that takes pictures
    (pasted, dropped, from a file) and text. Preview shows the typed card; the
    form closes once the note is added, and Add stores the pictures it shows."""
    templates = {"Front": "@German word @Audio\n/@German Sentence @Audio", "Back": "@English word, @English Sentence",
                 "Extra": "@Declension @Link", "Picture": "@Image", "Skipped": ""}
    shown, added = [], [False]

    def open_preview(card, parent):
        shown.append((card, parent))
        return added[0]

    form = insert_form.InsertDialog(templates, open_preview)
    form.show()
    qt.processEvents()
    assert form.tokens == ["German word", "Audio", "German Sentence", "English word", "English Sentence",
                           "Declension", "Link", "Image"]   # in the order the templates first use them
    assert list(form.inputs) == ["German word", "German Sentence", "English word", "English Sentence",
                                 "Declension", "Link", "Image"]   # none for @Audio
    assert isinstance(form.inputs["German word"].plain, QLineEdit) and isinstance(form.inputs["Link"].plain, QLineEdit)
    assert all(isinstance(form.inputs[t].plain, QPlainTextEdit) for t in ("German Sentence", "English Sentence"))
    assert all(field.is_rich() == (token != "Link") for token, field in form.inputs.items())   # rich text by default
    image_input = form.inputs["Image"]
    assert image_input.is_rich() and image_input.switch is None and image_input.rich.isVisible()
    assert image_input.picture_btn.isVisible() and not image_input.bar.isVisible() and not image_input.plain.isVisible()
    assert image_input.rich.height() == 40   # one line
    assert not any(label.text() == "@Audio" or label.text().startswith("No input")
                   for label in form.findChildren(QLabel))   # no row for @Audio
    form.preview_btn.click()
    assert shown == [] and form._status.text() == "Fill in at least one input"
    # Pictures: Ctrl+V of a copied picture, a file copied in the file manager, one from 🖼; text too.
    picture = image_input.rich
    blue_png, blue = _png()
    qt.clipboard().setImage(blue)   # the test platform's own clipboard
    picture.setFocus()
    QTest.keyClick(picture, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    pasted = re.findall(r'src="([^"]+)"', image_input.value())
    assert len(pasted) == 1 and pasted[0].startswith("dict_anki_pic_") and pasted[0].endswith(".jpg")
    assert QImage.fromData(form.pictures.data[pasted[0]]).size() == blue.size()
    name = f"dict_anki_pic_{hashlib.sha1(blue_png).hexdigest()[:16]}.png"
    with tempfile.TemporaryDirectory() as tmp:
        path, notes = pathlib.Path(tmp) / "Tisch.png", pathlib.Path(tmp) / "notes.txt"
        path.write_bytes(blue_png)
        notes.write_text("x")
        assert not picture.insert_picture_file(str(notes))
        assert image_input.note.isVisible() and image_input.note.text() == "notes.txt isn't a picture this app can show"
        picture.insertFromMimeData(_mime(urls=[QUrl.fromLocalFile(str(path))]))   # copied in the file manager
        assert not image_input.note.isVisible() and form.pictures.data[name] == blue_png   # the file's own bytes
        assert picture.insert_picture_file(str(path))   # the same picture again: the same media file
    picture.insertPlainText(" Ein Tisch")
    assert image_input.value() == f'<img src="{pasted[0]}"><img src="{name}"><img src="{name}"> Ein Tisch'
    # In @Image's one line each picture is a chip: a small thumbnail with its title beside it.
    assert form.pictures.titles == {pasted[0]: "Pasted picture", name: "Tisch.png"}
    chip = picture.loadResource(QTextDocument.ResourceType.ImageResource.value, QUrl(name))
    assert chip.height() / chip.devicePixelRatio() == 20 and chip.width() / chip.devicePixelRatio() > 60
    runs = [(length, char_format.toImageFormat()) for _position, length, _text, char_format
            in rich_text._fragments(picture.document()) if char_format.isImageFormat()]
    chips = [chip_format for _length, chip_format in runs]
    assert sum(length for length, _format in runs) == 3 and all(chip_format.height() == 20 for chip_format in chips)
    # centred on the line, so a chip beside text keeps the line one line high
    assert all(chip_format.verticalAlignment() == QTextCharFormat.VerticalAlignment.AlignMiddle for chip_format in chips)
    assert 40 <= picture.height() <= 120   # taller only when its chips need more lines
    form.inputs["German word"].set_text("der Tisch | die Tische")
    form.inputs["German Sentence"].set_text("Der Tisch ist groß.\nIch & du <b>")
    form.inputs["English word"].set_text("table\n\ndesk")
    form.preview_btn.click()
    card, parent = shown[-1]
    assert parent is form and form.isVisible() and form._status.text() == ""   # not added: the form stays as typed
    assert card["german"] == "der Tisch | die Tische" and card["english_words"] == ["table", "desk"]
    assert 'href="https://glosbe.com/de/en/Tisch" title="Open in Glosbe"' in card["link_html"]   # empty @Link
    assert card["image_html"] == image_input.value()
    assert card["media"] == {pasted[0]: form.pictures.data[pasted[0]], name: blue_png}   # what Add stores
    assert cards.render_field(templates["Picture"], card) == (
        f'<div style="text-align:center;color:black">{card["image_html"]}</div>')
    sounds = {("google/de", "der Tisch, die Tische", 100): "w.mp3",
              ("google/de", "Der Tisch ist groß. Ich & du <b>", 100): "s.mp3"}
    assert cards.render_field(templates["Front"], card, sounds=sounds) == (
        '<div style="text-align:center;color:black"><span lang="de" style="color:red"><b>der Tisch | die Tische'
        '</b></span> [sound:w.mp3]<br> [sound:s.mp3]</div>')   # gender colour from the article; /@: sound only
    assert "Ich &amp; du &lt;b&gt;" in card["german_sentences_html"]   # typed text is text
    back = cards.render_field(templates["Back"], card)
    assert "<b>table</b>" in back and "<b>desk</b>" in back and "Example sentences" not in back
    other = cards.manual_card({"Link": "example.com/a?b=1&c=2", "Declension": "des Tisches\ndem Tisch"})
    assert 'href="https://example.com/a?b=1&amp;c=2" title="Open link"' in other["link_html"]
    assert other["declension"].startswith('<details><summary style="cursor:pointer">Noun declension</summary>')
    assert other["german"] == "New card" and cards.render_field("@German word @Audio", other) == ""
    assert cards.render_field("@Image", other) == ""
    added[0] = True
    form.preview_btn.click()
    assert form.result() == QDialog.DialogCode.Accepted and not form.isVisible()

    # Preview & Add shows the typed card's pictures, downloads nothing, and
    # stores in Anki the pictures still in a field.
    with patch.object(app.PreviewDialog, "_start_workers"):
        typed = app.PreviewDialog(card, [], "Test", "Basic", {"Front": "@German word", "Picture": "@Image"})
    assert not typed._img_btns   # no Glosbe pictures to choose from
    assert typed.fields()["Picture"] == f'<div style="text-align:center;color:black">{card["image_html"]}</div>'
    assert typed._images[name].size() == blue.size()
    typed._views["Picture"].set_content(typed.fields()["Picture"].replace(f'<img src="{pasted[0]}">', ""), record=True)
    with patch.object(requests, "get", side_effect=AssertionError("no download")), \
            patch.object(preview_module, "anki", return_value=1) as anki, \
            patch.object(preview_module, "store_anki_media") as store:
        typed._on_add()
    assert {c.args[0]: c.args[1] for c in store.call_args_list} == {name: blue_png}   # the one taken out isn't stored
    assert anki.call_args.kwargs["note"]["fields"]["Picture"] == typed.fields()["Picture"]
    # A wide picture shows narrower in the preview only.
    wide = QImage(1200, 300, QImage.Format.Format_RGB32)
    view = widgets.FieldView({"wide.png": wide})
    assert view.loadResource(QTextDocument.ResourceType.ImageResource.value, QUrl("wide.png")).width() == 440


def check_clipboard(qt):
    """Copied text has no line break or invisible character that Anki would paste
    (AwesomeTTS puts them in its clip's name): no <p>/<div>, newline or marker."""
    copy_key = (Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    label = widgets.ContentLabel("der Eingang | die Eingänge (noun)")
    label.setSelection(0, 11)
    QTest.keyClick(label, *copy_key)
    assert qt.clipboard().text() == "der Eingang" and not qt.clipboard().mimeData().hasHtml()

    # A result row keeps its bold word (user request), not the theme's colour or its table.
    row = widgets.CopyLabel('<div style="color:#d4d4d4"><div><b>sleep in</b> <small>verb</small></div><table><tr>'
                            "<td>😀 Ich plane <b>auszuschlafen</b>.</td><td>I plan to <strong>sleep in</strong>."
                            "</td></tr></table></div>")
    row.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    document = QTextDocument()
    document.setHtml(row.text())
    german, english = "😀 Ich plane <b>auszuschlafen</b>.", "I plan to <b>sleep in</b>."

    def row_copied(first: str, last: str):
        start, end = document.find(first).selectionStart(), document.find(last).selectionEnd()
        row.setSelection(start, end - start)
        QTest.keyClick(row, *copy_key)
        mime = qt.clipboard().mimeData()
        return mime.text(), mime.html()

    assert row_copied("😀", "auszuschlafen.") == ("😀 Ich plane auszuschlafen.", german)
    assert row_copied("plane", "auszu") == ("plane auszu", "plane <b>auszu</b>")
    assert row_copied("Ich", "plane") == ("Ich plane", "")   # nothing emphasised: plain text only
    assert row_copied("😀", "to sleep in.") == ("😀 Ich plane auszuschlafen.\nI plan to sleep in.",
                                               german + "<br>" + english)

    view = widgets.FieldView({})
    view.set_content(widgets.FIELD_WRAPPER + '<b>der Eingang</b>[sound:a.mp3]<details><summary>Sätze</summary>'
                     "<p>Satz eins.</p><p>Satz zwei.</p></details></div>")
    view._on_link(QUrl("section:0"))
    html = view.html()

    def copied(first: str, last: str):
        cursor = view.document().find(first)
        cursor.setPosition(view.document().find(last).selectionEnd(), QTextCursor.MoveMode.KeepAnchor)
        view.setTextCursor(cursor)
        QTest.keyClick(view, *copy_key)
        mime = qt.clipboard().mimeData()
        return mime.text(), mime.html()

    assert copied("der", "Eingang") == ("der Eingang", "<b>der Eingang</b>")
    assert copied("der", "🔊") == ("der Eingang", "<b>der Eingang</b>")   # 🔊 is the view's, not text
    assert copied("Satz zwei", widgets._ZWSP) == ("Satz zwei.", "Satz zwei.")   # nor its end marker
    assert copied("Satz eins", "zwei.") == ("Satz eins.\nSatz zwei.", "Satz eins.<br>Satz zwei.")
    cursor = view.document().find("Satz zwei.")
    cursor.select(QTextCursor.SelectionType.BlockUnderCursor)   # takes the line break before it too
    view.setTextCursor(cursor)
    mime = view.createMimeDataFromSelection()
    assert (mime.text(), mime.html()) == ("Satz zwei.", "Satz zwei.")
    # Inside the preview a selection keeps its sound: cut and pasted back, nothing is lost.
    cursor = view.document().find("🔊")
    view.setTextCursor(cursor)
    view.cut()
    assert "[sound:a.mp3]" not in view.html()
    view.paste()
    assert view.html().count("[sound:a.mp3]") == html.count("[sound:a.mp3]") == 1

    editor = rich_text.RichTextEdit()
    editor.setHtml("<p>eins</p><p>zwei</p>")
    editor.selectAll()
    mime = editor.createMimeDataFromSelection()
    assert (mime.text(), mime.html()) == ("eins\nzwei", "eins<br>zwei")
    other = rich_text.RichTextEdit()
    other.insertFromMimeData(mime)
    assert rich_text.card_items(other.document()) == ["eins", "zwei"]   # paragraphs stay between editors


def check_rich_text(qt):
    """Insert form (user request): each text input but @Link has a "Rich text"
    switch that makes it a rich text editor; pasting keeps the source's
    formatting and pictures (user request); the card gets it, @Audio speaks the
    text without it."""
    shown = []
    form = insert_form.InsertDialog({"Front": "@German word @Audio\n@German Sentence @Audio",
                                     "Back": "@English word\n@Link"},
                                    lambda card, parent: shown.append(card) or False)
    form.show()
    qt.processEvents()
    word, sentence, meaning = (form.inputs[t] for t in ("German word", "German Sentence", "English word"))
    assert form.inputs["Link"].switch is None   # a URL has no formatting
    assert all(field.switch.text() == "Rich text" and field.switch.isChecked() and field.rich.isVisible()
               and not field.plain.isVisible() for field in (word, sentence, meaning))   # rich text by default
    # The format bar shows only above the input being typed in (user request).
    assert word.rich.hasFocus() and word.bar.isVisible()
    assert not sentence.bar.isVisible() and not meaning.bar.isVisible()
    sentence.rich.setFocus()
    assert sentence.bar.isVisible() and not word.bar.isVisible() and not meaning.bar.isVisible()
    form.inputs["Link"].plain.setFocus()   # a plain input: no bar anywhere
    assert not any(field.bar.isVisible() for field in form.inputs.values())
    sentence.rich.setFocus()
    form.preview_btn.setFocus()   # focus outside the inputs (a button, a dialog) leaves the bar
    assert sentence.bar.isVisible()
    # Typed text is text; the word starts bold, as on a plain card.
    sentence.set_text("Der Hund schläft.\nIch & du <b>")
    assert sentence.is_rich() and sentence.value() == "Der Hund schläft.\nIch &amp; du &lt;b&gt;"
    word.set_text("der Hund")
    assert word.value() == "<b>der Hund</b>" and word.text() == "der Hund"
    # Bold from the bar, italic from Ctrl+I, a text colour and a highlight on the selection.
    _select_words(sentence.rich, 4, 1)
    sentence.bar.bold.click()
    assert sentence.value().startswith("Der <b>Hund </b>schläft.") and sentence.bar.bold.isChecked()
    _select_words(sentence.rich, 0, 1)
    sentence.rich.setFocus()
    QTest.keyClick(sentence.rich, Qt.Key.Key_I, Qt.KeyboardModifier.ControlModifier)
    assert sentence.value().startswith("<i>Der </i><b>Hund </b>")
    _select_words(sentence.rich, 9, 1)
    sentence.bar.set_color(QColor("#ff0000"))
    sentence.bar.set_highlight(QColor("#ffff00"))
    # A picture in a sentence, too.
    blue_png, blue = _png()
    sentence.rich.moveCursor(QTextCursor.MoveOperation.End)
    sentence.rich.insertFromMimeData(_mime(image=blue))
    formatted = sentence.value()
    assert re.fullmatch(r'<i>Der </i><b>Hund </b><span style="color:#ff0000;background-color:#ffff00">schläft'
                        r'</span>\.\nIch &amp; du &lt;b&gt;<img src="dict_anki_pic_\w{16}\.jpg">', formatted)
    # Pasted from a web page: its formatting stays (font, size, bold, italic, a
    # coloured word, a highlight, a link to a web page); the page's own text
    # colour and background go, so the card's apply; no javascript: link.
    meaning.rich.selectAll()
    meaning.rich.insertFromMimeData(_mime(html=(
        '<meta charset="utf-8"><span style="color: rgb(32, 33, 36); font-family: Arial, sans-serif; '
        'font-size: 16px; background-color: rgb(255, 255, 255);"><b>dog</b> <i>hound</i> &amp; '
        '<span style="color: rgb(204, 0, 0)">red</span> <a href="https://en.wikipedia.org/wiki/Dog" '
        'style="color: rgb(51, 102, 204)">wiki</a> <a href="javascript:alert(1)">bad</a> '
        '<mark style="background-color: yellow">pet</mark></span>')))
    font = "font-family:'Arial',sans-serif;font-size:16px"
    assert meaning.value() == (
        f'<span style="{font}"><b>dog</b> <i>hound</i> &amp; </span><span style="{font};color:#cc0000">red</span>'
        f'<span style="{font}"> </span><a href="https://en.wikipedia.org/wiki/Dog"><span style="{font};color:#3366cc">'
        f'<u>wiki</u></span></a><span style="{font}"> bad </span>'
        f'<span style="{font};background-color:#ffff00">pet</span>')
    # Off: plain text without formatting or pictures; on again, unchanged: they are back.
    sentence.switch.click()
    assert not sentence.is_rich() and sentence.plain.isVisible() and not sentence.bar.isVisible()
    assert sentence.value() == "Der Hund schläft.\nIch & du <b>"
    sentence.switch.click()
    assert sentence.value() == formatted
    sentence.switch.click()
    sentence.set_text("Der Hund bellt.")
    sentence.switch.click()
    assert sentence.value() == "Der Hund bellt."   # edited as plain text: formatting gone
    _select_words(sentence.rich, 4, 1)
    sentence.rich.toggle_underline()
    sentence.rich.toggle_strikeout()
    assert sentence.value() == "Der <u><s>Hund </s></u>bellt."
    _select_words(sentence.rich, 0, 3)
    sentence.bar.clear.click()
    assert sentence.value() == "Der Hund bellt."
    _select_words(sentence.rich, 0, 2)
    sentence.rich.setFocus()
    QTest.keyClick(sentence.rich, Qt.Key.Key_B, Qt.KeyboardModifier.ControlModifier)
    form.preview_btn.click()
    card = shown[-1]
    assert card["german"] == "der Hund" and card["audio_text"] == "der Hund"
    assert card["headword_html"] == '<span lang="de" style="color:red"><b>der Hund</b></span>'
    assert card["german_sentences"] == ["<b>Der Hund </b>bellt."]
    assert card["english_words"] == ["dog hound & red wiki bad pet"]   # spoken without formatting
    assert f'<span style="font-size:1.15em"><span style="{font}"><b>dog</b>' in card["english_html"]
    assert 'href="https://glosbe.com/de/en/Hund"' in card["link_html"]   # from the word's text
    assert card["media"] == {}   # the sentence's picture went with its edit
    sounds = {("google/de", "der Hund", 100): "w.mp3", ("google/de", "Der Hund bellt.", 100): "s.mp3"}
    assert cards.render_field("@German word @Audio\n@German Sentence @Audio", card, sounds=sounds).count("[sound:") == 2
    # Un-bolding the word: no forced bold, as typed in the editor; the gender colour stays.
    word.rich.selectAll()
    word.bar.bold.click()
    form.preview_btn.click()
    assert shown[-1]["headword_html"] == '<span lang="de" style="color:red">der Hund</span>'
    # Rich lines with nothing to show are dropped; an all-empty form still asks for input.
    assert cards.manual_card({"Declension": "<b> </b>\ndes Hundes"}, {"Declension"})["declension"].endswith(
        "</summary>des Hundes</details>")
    for field in form.inputs.values():
        field.set_text("")
    count = len(shown)
    form.preview_btn.click()
    assert len(shown) == count and form._status.text() == "Fill in at least one input"
    form.close()

    # Lists and tables stay lists and tables.
    editor = rich_text.RichTextEdit()
    editor.insertFromMimeData(_mime(html=(
        '<p>Vorher</p><ul><li>eins</li><li>zwei<ol><li>a</li></ol></li></ul><table border="1" cellpadding="2">'
        '<tr><th>Kasus</th><td colspan="2">der Tisch</td></tr></table><p>danach<br>Zeile</p>')))
    cell = 'style="border:1px solid #808080;padding:2px"'
    assert [item for item in rich_text.card_items(editor.document()) if item] == [
        "Vorher", "<ul><li>eins</li><li>zwei<ol><li>a</li></ol></li></ul>",
        f'<table style="border-collapse:collapse"><tr><td {cell}><b>Kasus</b></td><td colspan="2" {cell}>der Tisch'
        '</td></tr></table>', "danach<br>Zeile"]
    # In the card a list is a block: not inside a <p>, no <br> beside it, its items spoken.
    listed = cards.manual_card({"German Sentence": "Erster Satz.\n<ul><li>eins</li><li>zwei</li></ul>",
                                "Image": "<b>Bild</b>\n<ul><li>x</li></ul>\nnach"}, {"German Sentence", "Image"})
    assert listed["german_sentences_html"].endswith(
        '<div lang="de" style="margin:12px 0"><ul><li>eins</li><li>zwei</li></ul></div></details>')
    assert listed["image_html"] == "<b>Bild</b><ul><li>x</li></ul>nach"
    assert cards.speech(listed, "German Sentence") == ("de", "Erster Satz. eins zwei")
    # Edited in the preview, a list that ends the collapsed sentences stays inside them.
    view = widgets.FieldView({})
    view.set_content(cards.render_field("@German Sentence", listed))
    view._on_link(QUrl("section:0"))   # open it
    view.document().find("Erster").insertText("Mein erster")
    edited = view.html()
    assert "Mein erster Satz." in edited and edited.index("zwei") < edited.index("</details>") and "<ul" in edited
    view._on_link(QUrl("section:0"))   # closed again: nothing changes
    assert view.html() == edited

    # Pictures a page links to are downloaded once each; a data: picture needs
    # no download; ones that can't be fetched (or are 1-pixel placeholders) go.
    red_png, red = _png("red", 50, 50)
    gets, problems = [], []

    def get(url, **kwargs):
        gets.append(url)
        if "fail" in url:
            raise requests.ConnectionError("offline")
        return _PictureDownload(red_png)

    editor = rich_text.RichTextEdit()
    editor.problem.connect(problems.append)
    with patch.object(rich_text.requests, "get", side_effect=get):
        editor.insertFromMimeData(_mime(html=(
            f'A <img src="data:image/png;base64,{base64.b64encode(blue_png).decode()}"> B <img '
            'src="https://ex.com/r.png" width="25"> C <img src="https://ex.com/r.png"> D <img '
            'src="https://ex.com/fail.png"> E <img src="/relative.png"> F <img '
            'src="data:image/gif;base64,R0lGODlhAQABAAAAACw=">')))
    blue_name = f"dict_anki_pic_{hashlib.sha1(blue_png).hexdigest()[:16]}.png"
    red_name = f"dict_anki_pic_{hashlib.sha1(red_png).hexdigest()[:16]}.png"
    assert gets == ["https://ex.com/r.png", "https://ex.com/fail.png"]
    assert rich_text.card_items(editor.document()) == [
        f'A <img src="{blue_name}"> B <img src="{red_name}" width="25"> C <img src="{red_name}"> D  E  F ']
    assert problems == ["2 pictures couldn't be downloaded"]
    # "Copy image" in a browser: the picture on the clipboard, not a download of its address.
    with patch.object(rich_text.requests, "get", side_effect=AssertionError("no download")):
        editor.insertFromMimeData(_mime(html='<img src="https://ex.com/big.png">', image=red))
    assert re.search(r'<img src="dict_anki_pic_\w{16}\.jpg">$', rich_text.card_items(editor.document())[0])

    # The dark editor shows colours readably; the card gets the real ones.
    editor = rich_text.RichTextEdit()
    editor.setPlainText("dunkel hell")
    _select_words(editor, 0, 1)
    editor.set_color(QColor("#000000"))
    _select_words(editor, 7, 1)
    editor.set_highlight(QColor("#ffeb3b"))
    runs = [(text, char_format.foreground().color()) for _position, _length, text, char_format
            in rich_text._fragments(editor.document())]
    assert runs[0][0] == "dunkel " and runs[0][1].lightnessF() > 0.6   # black shows light
    assert runs[-1][0] == "hell" and runs[-1][1].name() == "#1e1e1e"   # the light text shows dark on yellow
    exported = '<span style="color:#000000">dunkel </span><span style="background-color:#ffeb3b">hell</span>'
    assert rich_text.card_items(editor.document()) == [exported]
    # Copying gives the card's HTML; pasted back, its colours stay, black included.
    editor.selectAll()
    copied = editor.createMimeDataFromSelection()
    assert copied.text() == "dunkel hell" and exported in copied.html()
    again = rich_text.RichTextEdit()
    again.insertFromMimeData(copied)
    assert rich_text.card_items(again.document()) == [exported]
    check_clipboard(qt)
    # The same from a page: black there is the page's text colour, not formatting.
    page = rich_text.RichTextEdit()
    page.insertFromMimeData(_mime(html=exported))
    assert rich_text.card_items(page.document()) == ['dunkel <span style="background-color:#ffeb3b">hell</span>']

    # Ctrl+Shift+V pastes plain text, in the format where it goes; the menu offers it after Paste.
    form = insert_form.InsertDialog({"Back": "@English word"}, lambda card, parent: False)
    form.show()
    qt.processEvents()
    field = form.inputs["English word"]
    qt.clipboard().setMimeData(_mime(html="<b>fett</b>", text="fett"))   # the test platform's own clipboard
    field.rich.setFocus()
    QTest.keyClick(field.rich, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert field.value() == "<b>fett</b>"   # the meaning's bold, not the clipboard's
    field.rich.selectAll()
    field.bar.bold.click()
    field.rich.moveCursor(QTextCursor.MoveOperation.End)
    QTest.keyClick(field.rich, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(field.rich, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert field.value() == "fettfett<b>fett</b>"
    entries = []
    with patch.object(QMenu, "exec", lambda menu, *args: entries.extend(a.text() for a in menu.actions())):
        field.rich.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(4, 4),
                                                      field.rich.mapToGlobal(QPoint(4, 4))))
    paste = next(index for index, text in enumerate(entries) if text.replace("&", "").startswith("Paste"))
    assert entries[paste + 1] == "Paste as plain text\tCtrl+Shift+V"
    form.close()


def check():
    soup = BeautifulSoup(HTML, "html.parser")
    results = glosbe._parse_results(soup, "Eingang")
    assert [r["english"] for r in results] == ["entrance", "entry", "access"]
    assert results[0]["content"] == CONTENT
    assert results[2]["content"] == "access"
    assert results[0]["german_word"] == "der Eingang"
    assert results[0]["german_pos"] == "noun" and results[0]["gender"] == "m"
    assert "[..]" not in results[1]["html"]
    assert "wiktionary" not in results[0]["html"]
    assert '<strong>Eingang</strong>' in results[0]["html"]
    # Search results show an example's translation below it, not beside it (user request).
    rows = BeautifulSoup(results[0]["html"], "html.parser").select("table tr")
    assert [[cell["lang"] for cell in row.select("td")] for row in rows[:2]] == [["de"], ["en"]]
    assert "Sie hat" not in results[0]["english_html"]
    assert "She saw" in results[0]["english_examples"][0]
    assert results[0]["german_examples"] == ['Sie hat einen jungen Mann am <strong>Eingang</strong> gesehen.']
    assert glosbe._extract_images(soup) == [{
        "id": "332082", "description": "entrance", "url": "https://glosbe.com/fb_img/entrance.jpg",
    }]
    assert glosbe._parse_results(BeautifulSoup("<p>No results</p>", "html.parser"), "missing") == []
    verb = BeautifulSoup(HTML.replace("Eingang", "gehen").replace("<span>noun</span><span>masculine</span>", "<span>verb</span>"), "html.parser")
    assert glosbe._parse_results(verb, "gehen")[0]["german_pos"] == "verb"
    hostile = BeautifulSoup('<p><b onclick="bad()">bold</b><script>bad()</script><img src="bad"> &lt;safe&gt;</p>', "html.parser")
    assert glosbe._inline_html(hostile.p) == "<b>bold</b> &lt;safe&gt;"

    noun, declension = glosbe._parse_declension(BeautifulSoup(GRAMMAR, "html.parser"))
    assert noun == "der Eingang | die Eingänge"
    assert declension.startswith("<details><summary") and " open" not in declension
    assert "Eingängen" in declension and "script" not in declension
    # Centred like the rest of the card (text-align alone does not move a table).
    assert '<table align="center"' in declension and "margin:8px auto 0" in declension
    assert "text-align:left" not in declension and "text-align:center" in declension
    assert glosbe._parse_declension(BeautifulSoup("", "html.parser")) == ("", "")
    singular = GRAMMAR.replace('<th colspan="2">plural</th>', '').replace('<th>def.</th><th>noun</th></tr>', '</tr>')
    for plural in ('<td>die</td><td>Eingänge</td>', '<td>der</td><td>Eingänge</td>', '<td>den</td><td>Eingängen</td>'):
        singular = singular.replace(plural, '')
    assert glosbe._parse_declension(BeautifulSoup(singular, "html.parser"))[0] == "der Eingang"
    invalid_span = GRAMMAR.replace('colspan="3"', 'colspan="bad"')
    assert 'colspan="bad"' not in glosbe._parse_declension(BeautifulSoup(invalid_span, "html.parser"))[1]

    with patch.object(glosbe, "_get_session") as get_session:
        session = get_session.return_value
        response = session.get.return_value
        response.status_code = 200
        response.text = HTML
        # URL encoding is independent of the headword returned by Glosbe.
        with patch.object(glosbe, "_parse_declension", return_value=(noun, declension)):
            data = glosbe.fetch_search(" Straße/ä? ")
        assert session.get.call_args_list == [
            call("https://glosbe.com/de/en/Stra%C3%9Fe%2F%C3%A4%3F", timeout=10),
            call("https://glosbe.com/de/en/Eingang/fragment/details?phraseIndex=0&translationIndex=-1", timeout=10),
        ]
        assert data["results"][0]["german_word"] == noun
        assert data["results"][0]["declension"] == declension
        response.status_code = 404
        assert glosbe.fetch_search("missing") == {"results": [], "images": []}
        response.status_code = 429
        response.raise_for_status.side_effect = requests.HTTPError("429 Too Many Requests")
        try:
            glosbe.fetch_search("Eingang")
        except requests.HTTPError:
            pass
        else:
            raise AssertionError("HTTP failures must reach the UI")
    assert glosbe.fetch_search(" ") == {"results": [], "images": []}

    with patch.object(glosbe, "_get_session") as get_session:
        response = requests.Response()
        response.status_code = 200
        response._content = HTML.encode()
        get_session.return_value.get.side_effect = [response, requests.Timeout("grammar timeout")]
        partial = glosbe.fetch_search("Eingang")
        assert partial["results"] and partial["warning"]
        assert partial["results"][0]["german_word"] == "der Eingang"

    # Field templates: @tokens in any case, the longest name wins, other text kept.
    assert cards.parse_template(" @german  WORD, @Audio @Images ") == [
        ("token", "German word"), ("text", ", "), ("token", "Audio"), ("text", " @Images")]
    # What is typed between tokens stays as typed; Enter is a new line; // writes /.
    assert cards.parse_template("a//b //@German word\n@Link") == [
        ("text", "a/b /"), ("token", "German word"), ("text", "\n"), ("token", "Link")]
    eingang = cards.combine_meanings([cards.card_pair(r) for r in data["results"][:2]])
    spoken_word = noun.replace(" | ", ", ")
    word = cards.render_field("@German word", eingang)
    assert word.startswith('<div style="text-align:center;color:black"><span lang="de" style="color:red"><b>' + noun)
    # Only the word: the declension and the [+] link are tokens of their own.
    assert "Sie hat" not in word and "Noun declension" not in word and "[+]" not in word
    both = cards.render_field("@German word @German Sentence @Declension", eingang)
    assert both.index(noun) < both.index("Sie hat") < both.index("Der Eingang ist offen.") < both.index("Noun declension")
    # @Link always ends the field, right-aligned, wherever it is written.
    linked = cards.render_field("@Link @German word", eingang)
    assert linked.index(noun) < linked.index("[+]") and linked.endswith(eingang["link_html"] + "</div>")
    assert eingang["link_html"].startswith('<div style="text-align:right">')
    assert cards.LEGACY_OPTIONS["German word"] == "@German word @Audio\n@German Sentence\n@Declension @Link"
    # Tokens are inline: a separator sits beside them, a new line breaks the line.
    pair_html = cards.render_field("@German word, @English word // @Link", eingang)
    assert '(noun)</small></span>, <span lang="en"><span style="font-size:1.15em"><b>entrance</b>' in pair_html
    assert "</span> /<div style=\"text-align:right\">" in pair_html   # nothing dangles before a block
    assert widgets.plain_html(pair_html).startswith(noun + " (noun), entrance noun\n")
    lines = cards.render_field("@German word @Audio\n@German Sentence", eingang, sounds={("google/de", spoken_word, 100): "w.mp3"})
    assert "(noun)</small></span> [sound:w.mp3]<details><summary" in lines
    # Example sentences start collapsed, German and English, as before templates.
    assert eingang["german_sentences_html"].startswith(
        '<details><summary style="cursor:pointer">Beispielsätze</summary><p lang="de" style="margin:12px 0">Sie hat')
    assert eingang["english_sentences_html"].startswith(
        '<details><summary style="cursor:pointer">Example sentences</summary><p lang="en"')
    # Saved templates from when each token began a line keep that look.
    assert cards.upgrade_template("@German word @Image") == "@German word\n@Image"
    assert cards.upgrade_template("@German Sentence @Audio") == "@German Sentence @Audio"
    assert cards.upgrade_template("@English word, @English Sentence") == "@English word,\n@English Sentence"
    assert cards.card_sides(GOETHE) == (["de_word", "de_sentence", "de_audio"], ["en_word", "en_sentence"])
    moved = cards.render_field("@Declension @German word", eingang)
    assert moved.count("Noun declension") == 1 and moved.index("Noun declension") < moved.index(noun)
    assert cards.render_field("<b>x</b> @English word", eingang).startswith(
        '<div style="text-align:center;color:black">&lt;b&gt;x&lt;/b&gt; <span lang="en"')
    assert cards.render_field("@Image", eingang) == "" and cards.render_field(" ", eingang) == ""
    assert cards.render_field("@Image", eingang, '<img src="a.jpg">').endswith('<img src="a.jpg"></div>')
    pair = cards.card_pair(dict(data["results"][0], english_examples=["First sentence.", "Second sentence."]))
    english = BeautifulSoup(cards.combine_meanings([pair])["english_sentences_html"], "html.parser")
    assert len(english.select("p")) == 1 and english.p.get_text() == "First sentence. Second sentence."
    # Each @Audio speaks the closest text token before it (not @Image or @Audio), in
    # that text's language; on its own, the German word.
    spoken = noun.replace(" | ", ", ")
    assert cards.field_audio("@Audio", eingang) == [("google/de", spoken, 100)]
    assert cards.field_audio("@English word @Audio @German Sentence @Image @Audio", eingang) == [
        ("google/en", "entrance, entry", 100),
        ("google/de", "Sie hat einen jungen Mann am Eingang gesehen. Der Eingang ist offen.", 100)]
    assert cards.render_field("@Audio", eingang) == ""  # Not generated yet: nothing to send.
    with_sound = cards.render_field("@German word @Audio @Link", eingang, sounds={("google/de", spoken, 100): "word.mp3"})
    assert with_sound.count("[sound:word.mp3]") == 1 and with_sound.index("[sound:") < with_sound.index("[+]")
    # /@ shows nothing, but the @Audio after it speaks that content: sound only.
    assert cards.parse_template("/@German Sentence @Audio") == [
        ("silent", "German Sentence"), ("text", " "), ("token", "Audio")]
    sentences = ("google/de", "Sie hat einen jungen Mann am Eingang gesehen. Der Eingang ist offen.", 100)
    assert cards.field_audio("/@German Sentence @Audio", eingang) == [sentences]
    assert cards.render_field("/@German Sentence @Audio", eingang, sounds={sentences: "s.mp3"}) == (
        '<div style="text-align:center;color:black">[sound:s.mp3]</div>')
    assert cards.render_field("/@English word", eingang) == ""
    assert cards.field_audio("/@English word @Audio", eingang) == [("google/en", "entrance, entry", 100)]
    assert cards.field_audio("@German word /@Audio", eingang) == []   # A silenced @Audio is no clip.
    # A voice and speed chosen for a token (Settings) speak it; the others keep Google's.
    tanja = {"German word": ("edge/de-DE-TanjaNeural", 80)}
    assert cards.field_audio("@Audio @English word @Audio", eingang, tanja) == [
        ("edge/de-DE-TanjaNeural", spoken, 80), ("google/en", "entrance, entry", 100)]
    assert cards.render_field("@German word @Audio", eingang, sounds={("edge/de-DE-TanjaNeural", spoken, 80): "k.mp3"},
                              voices=tanja).count("[sound:k.mp3]") == 1
    # Google's clips keep their names from before voices; every voice and speed has names of its own.
    names = {(voice, speed): cards.audio_filename(voice, "Hand", speed) for voice, speed in (
        ("google/de", 100), ("google/de", 50), ("google/en", 100), ("google/en-co.uk", 100),
        ("edge/de-DE-TanjaNeural", 100), ("edge/de-DE-TanjaNeural", 80), ("piper/de_DE-thorsten-high", 100))}
    assert len(set(names.values())) == len(names)
    assert names[("google/en", 100)] == "google-" + "-".join(
        hashlib.sha1(b"en:Hand").hexdigest()[i:i + 8] for i in range(0, 40, 8)) + ".mp3"
    assert names[("edge/de-DE-TanjaNeural", 80)].startswith("edge-")
    assert names[("piper/de_DE-thorsten-high", 100)].startswith("piper-")
    assert names[("piper/de_DE-thorsten-high", 100)].endswith(".wav")
    # Masculine red, feminine blue, neuter green; nouns without a gender label use the article.
    for gender, color in (("f", "blue"), ("n", "green")):
        recolored = cards.combine_meanings([cards.card_pair(dict(data["results"][0], gender=gender))])
        assert f'<span lang="de" style="color:{color}">' in cards.render_field("@German word", recolored)
    assert cards.card_pair(dict(data["results"][0], gender=None, german_word="das Haus"))["gender"] == "n"
    idiom = cards.card_pair(dict(data["results"][0], gender=None, german_word="die Daumen drücken", german_pos="verb"))
    assert idiom["gender"] is None
    assert '<span lang="de"><b>' in cards.render_field("@German word", cards.combine_meanings([idiom]))
    # Fields the note type's cards never display ({{#F}} only tests a field).
    shown = cards.shown_fields(GOETHE)
    assert {"de_word", "de_sentence", "de_audio", "en_word", "en_sentence"} <= shown
    assert "picture" not in shown and "en_note" not in shown

    qt = QApplication.instance() or QApplication([])
    with patch.object(app, "load_config", return_value={}), patch.object(app.MainWindow, "_populate_anki"):
        window = app.MainWindow()
    window.deck_combo.addItem("Test")
    basic = {"Card 1": {"Front": "{{Front}}", "Back": "{{FrontSide}}<hr id=answer>{{Back}}"}}
    with patch.object(app, "anki", side_effect=fake_anki(["Front", "Back", "Grammar"], basic)):
        window._on_model_changed("Basic")
    window.field_edits["Front"].setText("@German word @Audio @German Sentence")
    window.field_edits["Back"].setText("@English word @English Sentence")
    window.field_edits["Grammar"].setText("@Declension")
    window._on_results(data)
    assert window.results_list.count() == 4
    assert not window.findChildren(widgets.FieldView)  # Field HTML belongs only in the popup.
    first = window.results_list.item(1)
    assert first.text() == CONTENT
    first.setCheckState(Qt.CheckState.Checked)
    assert window.preview_btn.isEnabled()
    # Each template's sample shows on hover, not in a column beside it.
    front_edit = window.field_edits["Front"]
    assert window.map_form.itemAt(0, QFormLayout.ItemRole.FieldRole).widget() is front_edit
    assert window._samples["Front"] == noun + " (noun) 🔊 · Beispielsätze"   # collapsed, as on the card
    tip = widgets.plain_html(front_edit.toolTip())
    assert tip.startswith(noun + " (noun) 🔊\nBeispielsätze") and "/@" in tip and "//" in tip
    assert window._samples["Grammar"].startswith("⚠ No card of this note type shows Grammar")
    assert "⚠ No card" in window.field_edits["Grammar"].toolTip()
    assert window._field_labels["Grammar"].toolTip().startswith("⚠") and not window._field_labels["Front"].toolTip()
    window._filter_edit.setText("entry")
    lst = window.results_list
    assert lst.item(1).text().startswith("entry noun")
    assert first.checkState() == Qt.CheckState.Checked
    # Reordering closes row labels; every meaning row gets one back, dimming included.
    assert all(isinstance(lst.itemWidget(lst.item(i)), app._SelectableMeaning) for i in range(1, lst.count()))
    dimmed = [lst.item(i).data(Qt.ItemDataRole.ForegroundRole) is not None for i in range(1, lst.count())]
    assert dimmed == [False, False, True]  # "access" does not match "entry".
    assert ["#5a5a5a" in lst.itemWidget(lst.item(i)).text() for i in range(1, lst.count())] == dimmed
    window._copy_rows(window._checked_items())
    assert qt.clipboard().text() == noun + " (noun) → " + CONTENT
    window._filter_edit.clear()
    window.show()
    qt.processEvents()
    assert not window.grab().isNull()  # Exercise rich item delegate painting.

    # Result rows: mouse-selectable text beside a still-clickable native checkbox.
    label = lst.itemWidget(first)
    assert label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    assert widgets.plain_html(label.text()).startswith("entrance noun")
    assert label.geometry().left() > lst.visualItemRect(first).left()
    assert all(lst.itemWidget(lst.item(i)).heightForWidth(lst.itemWidget(lst.item(i)).width())
               <= lst.itemWidget(lst.item(i)).height() for i in range(1, lst.count()))  # nothing clipped
    label.setSelection(0, len("entrance"))
    QTest.keyClick(label, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert qt.clipboard().text() == "entrance"
    first.setCheckState(Qt.CheckState.Unchecked)
    first.setCheckState(Qt.CheckState.Checked)
    assert label.selectedText() == "entrance"  # Check toggles keep the selection.
    menus = []
    def fake_exec(menu, *args):
        menus.append([action.text() for action in menu.actions() if action.text()])
        menu.actions()[0].trigger()
    qt.clipboard().clear()
    with patch.object(app.QMenu, "exec", fake_exec):
        window._on_results_context_menu(label.geometry().center())
    assert menus[0] == ["Copy", "Copy checked (1)", "Copy this row"]
    assert qt.clipboard().text() == "entrance"
    label.setSelection(0, 0)
    QTest.keyClick(label, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert qt.clipboard().text() == noun + " (noun) → " + CONTENT  # No selection: row copy.
    with patch.object(app.QMenu, "exec", fake_exec):
        window._on_results_context_menu(label.geometry().center())
    assert menus[1] == ["Copy checked (1)", "Copy this row"]
    label.setSelection(0, 0)
    QTest.mouseClick(label, Qt.MouseButton.LeftButton)
    assert lst.currentItem() is first  # Clicking text still selects the row.
    # Double-click selects one line: a sentence of one language, even if it wraps (user request).
    row = app._SelectableMeaning(lst, first, None)
    row.setText('<div style="color:#d4d4d4"><div style="font-size:1.15em"><b>sleep in</b> <small>verb</small></div>'
                "<p>to sleep late</p><table style='width:100%;margin:8px 0'><tr>"
                "<td style='width:50%;padding:6px 10px'>Morgen hab ich frei und plane <b>auszuschlafen</b>.</td>"
                "<td style='width:50%;padding:6px 10px'>Tomorrow's my day off and I plan to sleep in.</td>"
                "</tr></table></div>")
    row.resize(260, row.heightForWidth(260))
    row.show()
    qt.processEvents()
    lines = set()
    for y in range(8, row.height() - 4, 6):
        for x in (20, 60, 100, 150, 190, 230):
            QTest.mouseDClick(row, Qt.MouseButton.LeftButton, pos=QPoint(x, y))
            lines.add(row.selectedText())
            german_side = x < 130
            if row.selectedText().startswith(("Morgen", "Tomorrow")):
                assert row.selectedText().startswith("Morgen") == german_side, (x, y)
    assert lines == {"sleep in verb", "to sleep late", "Morgen hab ich frei und plane auszuschlafen.",
                     "Tomorrow's my day off and I plan to sleep in."}, lines
    # Moving while the second click is held keeps the line.
    middle = QPoint(60, row.height() - 25)
    QTest.mousePress(row, Qt.MouseButton.LeftButton, pos=middle)
    QTest.mouseRelease(row, Qt.MouseButton.LeftButton, pos=middle)
    qt.sendEvent(row, QMouseEvent(QEvent.Type.MouseButtonDblClick, QPointF(middle), QPointF(middle),
                                  Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                                  Qt.KeyboardModifier.NoModifier))
    qt.sendEvent(row, QMouseEvent(QEvent.Type.MouseMove, QPointF(200, 20), QPointF(200, 20),
                                  Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                                  Qt.KeyboardModifier.NoModifier))
    assert row.selectedText() == "Morgen hab ich frei und plane auszuschlafen."
    QTest.mouseRelease(row, Qt.MouseButton.LeftButton, pos=middle)
    row.deleteLater()
    assert widgets.plain_selection("a\u2029b\ufdd0c\ufdd1\u2029") == "a\nb\nc"

    # Labels are persistent editors; checkbox clicks and Space must still toggle.
    def click_check(item):
        option = QStyleOptionViewItem()
        lst.initViewItemOption(option)
        option.rect = lst.visualItemRect(item)
        lst.itemDelegate().initStyleOption(option, lst.indexFromItem(item))
        rect = lst.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, lst)
        assert not lst.itemWidget(item).geometry().intersects(rect)
        QTest.mouseClick(lst.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, rect.center())
    window.activateWindow()
    QTest.qWaitForWindowActive(window)
    label.setFocus()
    label.setSelection(0, 3)
    click_check(first)  # Leaving the label must not swallow this click.
    assert first.checkState() == Qt.CheckState.Unchecked
    click_check(first)
    assert first.checkState() == Qt.CheckState.Checked
    second = lst.item(2)
    lst.setFocus()
    lst.setCurrentItem(second)
    QTest.keyClick(lst, Qt.Key.Key_Space)
    assert second.checkState() == Qt.CheckState.Checked
    QTest.keyClick(lst, Qt.Key.Key_Space)
    assert second.checkState() == Qt.CheckState.Unchecked
    QTest.keyClick(lst, Qt.Key.Key_Down)
    assert lst.currentRow() == 3 and qt.focusWidget() is lst  # Focus stays in the list.

    # Field Mapping: typing @ lists every token, letters filter, Enter/Tab insert.
    edit = window.field_edits["Back"]
    edit.clear()
    edit.setFocus()
    QTest.keyClicks(edit, "@")
    popup = edit.token_popup()
    assert popup.isVisible() and popup.model().rowCount() == len(cards.TOKENS)
    QTest.keyClicks(edit, "sent")
    assert [popup.model().index(i, 0).data() for i in range(popup.model().rowCount())] == [
        "@German Sentence", "@English Sentence"]
    QTest.keyClick(popup, Qt.Key.Key_Return)
    assert edit.text() == "@German Sentence " and not popup.isVisible()
    QTest.keyClicks(edit, "@AU")
    QTest.keyClick(popup, Qt.Key.Key_Tab)
    assert edit.text() == "@German Sentence @Audio " and edit.hasFocus()
    edit.undo()  # Inserting a token is one undo step.
    assert edit.text() == "@German Sentence @AU"
    # Enter (list closed) starts a new line, and the box grows to show it.
    one_line = edit.height()
    edit.setText("")
    QTest.keyClicks(edit, "@German word,")
    assert not popup.isVisible()
    QTest.keyClick(edit, Qt.Key.Key_Return)
    QTest.keyClicks(edit, "@English word")
    assert edit.text() == "@German word,\n@English word" and edit.height() > one_line
    assert window._samples["Back"].startswith(noun + " (noun), · entrance noun")
    edit.setText("@English word @English Sentence")

    window.results_list.item(2).setCheckState(Qt.CheckState.Checked)
    with patch.object(app, "save_config") as save, patch.object(app, "PreviewDialog") as dialog_type:
        window._open_preview()
        kwargs = dialog_type.call_args.kwargs
        card = kwargs["card"]
        assert card["german"] == noun + " (noun)"
        assert kwargs["templates"] == {"Front": "@German word @Audio @German Sentence",
                                       "Back": "@English word @English Sentence", "Grammar": "@Declension"}
        assert kwargs["hidden_fields"] == {"Grammar"}  # Basic's cards never show Grammar.
        assert kwargs["card_templates"] == basic   # the preview lays the card out in its order
        assert kwargs["config"] is window.config   # Settings saves the chosen voices there
        assert save.call_args.args[0]["templates"][kwargs["model"]] == kwargs["templates"]
        assert "entrance" in card["english_html"] and "entry" in card["english_html"]
        assert card["english_html"].index("entrance") < card["english_html"].index("entry")
        assert "<hr>" not in card["english_html"] and "<br/><br/>" not in card["english_html"]  # no gaps
        assert card["german_sentences"] == ["Sie hat einen jungen Mann am <strong>Eingang</strong> gesehen.",
                                            "Der Eingang ist offen."]
        assert "Sie hat einen jungen Mann" not in card["english_html"]
        assert 'href="https://glosbe.com/de/en/Eingang"' in card["link_html"] and "[+]" in card["link_html"]

    # Insert, before Preview: the form gets the templates; its Preview is the usual popup.
    insert, preview_button = window.insert_btn.geometry(), window.preview_btn.geometry()
    assert window.insert_btn.isEnabled() and insert.right() < preview_button.left()
    assert insert.center().y() == preview_button.center().y()
    with patch.object(app, "save_config") as save, patch.object(app, "InsertDialog") as form_type, \
            patch.object(app, "PreviewDialog") as dialog_type:
        form_type.return_value.exec.return_value = QDialog.DialogCode.Accepted
        dialog_type.return_value.exec.return_value = QDialog.DialogCode.Accepted
        window._open_insert()
        typed_templates, open_preview = form_type.call_args.args
        assert typed_templates == kwargs["templates"] and save.called
        assert open_preview({"german": "x"}, form_type.return_value) is True
        typed = dialog_type.call_args.kwargs
        assert typed["card"] == {"german": "x"} and typed["images"] == []   # no Glosbe pictures to choose
        assert typed["parent"] is form_type.return_value
        assert typed["config"] is window.config and typed["templates"] == kwargs["templates"]
    assert window.status_lbl.text().startswith("✓  Added your card to")

    # Preview: a row per field (name + template, Edit / Preview and HTML tabs), as
    # before the HTML preview; selectable and editable; Add sends what it shows.
    templates = {"Front": "@German word @Audio\n@German Sentence\n@Declension @Link",
                 "Back": "@English word @English Sentence", "Image": "@Image", "Skipped": " "}
    with patch.object(app.PreviewDialog, "_start_workers"):
        preview = app.PreviewDialog(card, data["images"], "Test", "Basic", templates, hidden_fields={"Image"})
    preview.show()
    qt.processEvents()
    views = preview._views
    view = views["Front"]
    spoken = noun.replace(" | ", ", ")
    sound = cards.audio_filename("google/de", spoken)   # normal speed
    assert sound == "google-234263bd-240e2ee1-c767bdc2-b3e92d75-1207f5a7.mp3"  # Same naming as before.
    assert preview._requests == [("google/de", spoken, 100)]
    assert list(preview.fields()) == list(views) == ["Front", "Back", "Image"]  # Empty template: left out.
    shown = view.toPlainText()
    assert shown.startswith(noun + " (noun) 🔊\n▸ Beispielsätze") and "\n\n" not in shown   # The clip's name is known before the audio.
    assert "Sie hat" not in shown and "Eingängen" not in shown and shown.index("Noun declension") < shown.index("[+]")
    captions = [label.text() for label in preview.findChildren(QLabel)]
    assert "<b>Front</b><br><small>@German word @Audio<br>@German Sentence<br>@Declension @Link</small>" in captions
    assert any(c.startswith("<b>Image</b>") and "not shown on any card" in c for c in captions)
    tabs = view.parentWidget().parentWidget()
    assert isinstance(tabs, QTabWidget) and [tabs.tabText(i) for i in range(tabs.count())] == ["Edit / Preview", "HTML"]
    assert all(preview._sources[f].toPlainText() == html for f, html in preview.fields().items())
    assert views["Image"].toPlainText() == "" and views["Image"].placeholderText() == "(empty)"
    flags = view.textInteractionFlags()
    assert not view.isReadOnly() and flags & Qt.TextInteractionFlag.TextEditable
    assert flags & Qt.TextInteractionFlag.TextSelectableByMouse and flags & Qt.TextInteractionFlag.LinksAccessibleByMouse
    assert view.height() >= view.document().size().height()  # The whole field shows.
    view._on_link(QUrl("section:1"))
    assert "▾ Noun declension" in view.toPlainText() and "Eingängen" in view.toPlainText()
    view._on_link(QUrl("section:1"))
    assert "Eingängen" not in view.toPlainText()
    view._on_link(QUrl("section:0"))   # the German example sentences open like the declension
    shown = view.toPlainText()
    assert "▾ Beispielsätze" in shown and shown.index("Sie hat") < shown.index("Der Eingang ist offen.")
    with patch.object(widgets.QDesktopServices, "openUrl") as open_url:
        view._on_link(QUrl("https://glosbe.com/de/en/Eingang"))
        view._on_link(QUrl("file:///etc/passwd"))
        assert open_url.call_count == 1
    # Black and centred; the headword in its gender colour; only [+] on the right, last.
    front = preview.fields()["Front"]
    assert front.startswith('<div style="text-align:center;color:black"><span lang="de" style="color:red">')
    assert front.count("<details>") == 2 and '<table align="center"' in front and "text-align:left" not in front
    assert front.endswith('<div style="text-align:right"><a style="color:#0078d4" '
                          'href="https://glosbe.com/de/en/Eingang" title="Open in Glosbe">[+]</a></div></div>')
    assert f"[sound:{sound}]" in front
    # No picture chosen, no audio yet: neither is sent (the clip's tag is dropped).
    with patch.object(preview_module, "anki", return_value=1) as anki, \
            patch.object(preview_module, "store_anki_media") as store:
        preview._on_add()
        note = anki.call_args.kwargs["note"]
        assert note["fields"]["Front"] == front.replace(f"[sound:{sound}]", "") and note["fields"]["Image"] == ""
        assert note["tags"] == ["glosbe"] and note["modelName"] == "Basic"
        store.assert_not_called()
    preview.show()
    # Clicking 🔊 plays its clip, in an editable view too.
    clicked = []
    view.sound_clicked.connect(clicked.append)
    cursor = view.textCursor()
    cursor.setPosition(utf16(view.toPlainText(), view.toPlainText().index("🔊")))
    icon = view.cursorRect(cursor)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(icon.right() + 6, icon.center().y()))
    assert clicked == [sound]
    # Edits reach the field (and its HTML tab); the collapsed declension, sound tag and [+] survive them.
    text = view.toPlainText()
    cursor.setPosition(utf16(text, text.index("offen.") + len("offen.")))
    view.setTextCursor(cursor)
    QTest.keyClicks(view, " Neu")
    edited = preview.fields()["Front"]
    assert "offen. Neu" in edited and f"[sound:{sound}]" in edited and "🔊" not in edited
    assert edited.count("<details>") == 2 and "Eingängen" in edited and "glosbe.com/de/en/Eingang" in edited
    assert preview._sources["Front"].toPlainText() == edited
    assert edited.startswith('<div style="text-align:center;color:black">') and chr(0x200B) not in edited
    assert "#ffffff" not in edited and "white" not in edited   # shown white on black, stored black
    assert preview._dirty == {"Front"}
    view._on_link(QUrl("section:1"))  # Sections still open and close; that is no edit.
    assert "Eingängen" in view.toPlainText() and preview.fields()["Front"] == edited
    view._on_link(QUrl("section:1"))
    for _ in range(4):
        QTest.keyClick(view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert preview.fields()["Front"] == front  # Undo walks back keystroke by keystroke.
    for _ in range(4):
        view.redo()
    assert preview.fields()["Front"] == edited
    # The HTML tab edits the source; the preview follows and Add sends it.
    back_source = preview._sources["Back"]
    back_source.setPlainText(back_source.toPlainText().replace("<b>entrance</b>", "<b>ENTRANCE</b>"))
    assert "ENTRANCE" in views["Back"].toPlainText() and "<b>ENTRANCE</b>" in preview.fields()["Back"]
    assert preview._dirty == {"Front", "Back"}
    # A chosen picture appears in the preview, in the field and in Anki's media,
    # also when its download finishes after it was chosen.
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    picture = QImage(40, 30, QImage.Format.Format_RGB32)
    picture.fill(QColor("red"))
    picture.save(buffer, "PNG")
    png = bytes(buffer.data())
    image_view = views["Image"]
    preview._img_btns[0].click()
    name = "dict_anki_glosbe_img_332082.jpg"
    assert preview.fields()["Image"] == f'<div style="text-align:center;color:black"><img src="{name}"></div>'
    assert preview.fields()["Front"] == edited  # Front has no @Image.
    preview._on_thumbnail(0, QPixmap.fromImage(picture), png)
    qt.processEvents()
    assert shown_images(image_view) == [name]
    assert image_view.loadResource(QTextDocument.ResourceType.ImageResource.value, QUrl(name)).size() == picture.size()
    assert image_view.loadResource(QTextDocument.ResourceType.ImageResource.value, QUrl("other.jpg")) is None
    pixels = image_view.viewport().grab().toImage()
    assert any(pixels.pixelColor(x, y) == QColor("red")
               for x in range(0, pixels.width(), 2) for y in range(0, pixels.height(), 2))  # Drawn.
    # An edited field keeps its text when the picture changes.
    cursor = image_view.textCursor()
    cursor.setPosition(0)
    image_view.setTextCursor(cursor)
    QTest.keyClicks(image_view, "Bild")
    assert "Bild" in preview.fields()["Image"] and name in preview.fields()["Image"]
    preview._no_image_btn.click()
    assert "Bild" in preview.fields()["Image"] and "<img" not in preview.fields()["Image"]
    preview._img_btns[0].click()
    assert "Bild" in preview.fields()["Image"] and preview.fields()["Image"].count(name) == 1
    assert shown_images(image_view) == [name]
    # Audio arrives: the play link plays it and Add stores it.
    played = []
    preview._autoplay = True   # as when a generation run starts
    with patch.object(preview, "_on_play", side_effect=lambda: played.append(1)):
        preview._on_audio_ready("google/de", spoken, 100, b"mp3")
        preview._on_audio_ready("google/de", spoken, 100, b"mp3")
    assert played == [1]  # Only the first clip of a run plays by itself.
    assert preview.fields()["Front"] == edited  # Audio doesn't touch the edits.
    with patch.object(preview._player, "setSource") as set_source, patch.object(preview._player, "play") as play:
        view._on_link(QUrl("sound:" + sound))
    assert clicked == [sound, sound] and play.call_count == 1
    assert pathlib.Path(set_source.call_args.args[0].toLocalFile()).read_bytes() == b"mp3"
    displayed = preview.fields()
    with patch.object(preview_module, "anki", return_value=1) as anki, \
            patch.object(preview_module, "store_anki_media") as store:
        preview._on_add()
        fields = anki.call_args.kwargs["note"]["fields"]
    assert fields == displayed  # Anki gets exactly what the preview showed, edits included.
    assert {c.args[0]: c.args[1] for c in store.call_args_list} == {name: png, sound: b"mp3"}
    preview.show()
    with patch.object(preview, "_start_audio_worker") as start:
        preview._on_regenerate()  # The old clip is dropped until the new one arrives.
        start.assert_called_once()
    assert "[sound:" not in preview._payload()["Front"] and not preview._add_btn.isEnabled()
    # Resizing never re-renders: setHtml during a resize once duplicated documents.
    texts = {field: v.toPlainText() for field, v in views.items()}
    for i in range(30):
        preview.resize(560 + i * 9, 600 + i * 3)
        qt.processEvents()
        assert {field: v.toPlainText() for field, v in views.items()} == texts, i
    assert all(v.height() >= v.document().size().height() for v in views.values())
    assert not any(label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
                   for label in preview.findChildren(QLabel))
    preview.close()

    # Rows follow the first card (front, then back), then fields no card shows.
    seven = ["de_word", "de_sentence", "en_word", "en_sentence", "en_note", "de_audio", "picture"]
    with patch.object(app.PreviewDialog, "_start_workers"):
        rows = app.PreviewDialog(card, [], "Test", "Goethe", {f: "@English word" for f in seven},
                                 hidden_fields={"en_note", "picture"}, card_templates=GOETHE)
    rows.show()
    qt.processEvents()
    assert rows._card_order() == (["de_word", "de_sentence", "de_audio"], ["en_word", "en_sentence"], [],
                                  ["en_note", "picture"])
    form = rows._fields_scroll.widget().layout()
    assert isinstance(form, QFormLayout)
    names = [form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget().text().split("</b>")[0][3:]
             for row in range(form.rowCount())]
    assert names == ["de_word", "de_sentence", "de_audio", "en_word", "en_sentence", "en_note", "picture"]
    assert list(rows.fields()) == seven   # Anki still gets every field by name.
    stored = rows.fields()["en_word"]
    assert 'color:black' in stored and "background" not in stored   # black is only how it is shown
    pixels = rows._views["en_word"].viewport().grab().toImage()
    colors = {pixels.pixelColor(x, y).name() for x in range(0, pixels.width(), 2) for y in range(0, pixels.height(), 2)}
    # The app's own background, as before; the field's black text in the app's text colour.
    assert "#000000" in colors and "#ffffff" in colors   # black preview, the field's black text shown white
    rows.close()

    # English content gets an English voice.
    assert cards.field_audio("@English Sentence @Image @Audio", card) == [
        ("google/en", "She saw a young man at the entrance. The entry is open.", 100)]
    with patch.object(app.PreviewDialog, "_start_workers"):
        english = app.PreviewDialog(card, [], "Test", "Basic", {"Back": "@English word @Audio", "Front": "@Audio"})
    assert english._requests == [("google/de", spoken, 100), ("google/en", "entrance, entry", 100)]  # Word first.
    assert english._audio_lbl.text() == "Generating audio…"
    english.close()
    with patch.object(app.PreviewDialog, "_start_workers"):
        silent = app.PreviewDialog(card, [], "Test", "Basic", {"Back": "@English word"})
    assert silent._requests == [] and "No @Audio" in silent._audio_lbl.text()
    silent.close()
    got, failed = [], []
    with patch.object(voice_settings, "synthesize",
                      side_effect=[b"mp3", tts.TTSError("Microsoft Edge failed: No audio was received")]) as synth:
        worker = preview_module.AudioWorker([("google/en", "entrance, entry", 100),
                                             ("edge/de-DE-TanjaNeural", "x", 80)])
        worker.ready.connect(lambda *clip: got.append(clip))
        worker.error.connect(failed.append)
        worker.start()
        worker.wait()
        qt.processEvents()
    assert [c.args[:3] for c in synth.call_args_list] == [("google/en", "entrance, entry", 100),
                                                          ("edge/de-DE-TanjaNeural", "x", 80)]
    assert got == [("google/en", "entrance, entry", 100, b"mp3")]
    assert failed == ["Microsoft Edge failed: No audio was received"]
    check_engines()
    check_voice_settings(qt, card, spoken)
    check_insert(qt)
    check_rich_text(qt)

    # Only the headword below the search bar and result rows are selectable.
    assert window._word_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    window._word_label.setSelection(0, 3)
    QTest.keyClick(window._word_label, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert qt.clipboard().text() == window._word_label.text()[:3]
    # Editable combos open no list when the text is clicked ("stuck" on Windows).
    assert not window.deck_combo.isEditable() and not window.model_combo.isEditable()
    selectable = Qt.TextInteractionFlag.TextSelectableByMouse
    field_labels = [window.map_form.itemAt(row, QFormLayout.ItemRole.LabelRole).widget()
                    for row in range(window.map_form.rowCount())]
    for label in [window.status_lbl, *field_labels]:
        assert not label.textInteractionFlags() & selectable, label.text()
    window.close()

    # Anki lists load off the UI thread; saved choices select the real items.
    assert urlparse(integrations.ANKI_URL).hostname == "127.0.0.1"  # localhost = ~2 s on Windows
    loader = app.AnkiLoader()
    got = []
    loader.loaded.connect(lambda decks, models: got.append((decks, models)))
    with patch.object(app, "anki", side_effect=[["b", "a"], ["M"]]):
        loader.start()
        loader.wait()
    qt.processEvents()
    assert got == [(["a", "b"], ["M"])]
    seven = ["de_word", "de_sentence", "en_word", "en_sentence", "en_note", "de_audio", "picture"]
    goethe = fake_anki(seven, GOETHE)
    saved = {"deck": "B", "model": "Goethe",
             "mappings": {"Goethe": {"de_word": "Removed option", "en_word": "English translation",
                                     "picture": "Image"}}}
    saved["templates"] = {"Other": {"f": "@German word @Image"}}   # saved before text was kept as typed
    with patch.object(app, "load_config", return_value=saved), patch.object(app.MainWindow, "_populate_anki"):
        loaded = app.MainWindow()
    assert loaded.config["templates"].pop("Other") == {"f": "@German word\n@Image"}
    assert loaded.config["template_format"] == 2
    loaded._set_status(loaded._ANKI_LOADING)
    with patch.object(app, "anki", side_effect=goethe):
        loaded._on_anki_loaded(["A", "B", "C"], ["Basic", "Goethe"])
    assert (loaded.deck_combo.currentIndex(), loaded.model_combo.currentIndex()) == (1, 1)
    assert list(loaded.field_edits) == seven and loaded.status_lbl.text() == ""
    # Settings from before templates keep their content; unknown options are skipped.
    assert loaded.field_edits["de_word"].text() == ""
    assert loaded.field_edits["en_word"].text() == "@English word\n@English Sentence"
    assert loaded.field_edits["picture"].text() == "@Image"
    assert loaded._samples["picture"].startswith("⚠ No card of this note type shows picture")
    assert loaded._samples["de_word"] == "Skipped: this field stays empty"
    loaded.config["templates"] = {"Goethe": {"en_note": "@Image"}}  # Saved templates win.
    with patch.object(app, "anki", side_effect=goethe):
        loaded._on_model_changed("Goethe")
    assert loaded.field_edits["en_note"].text() == "@Image" and loaded.field_edits["en_word"].text() == ""
    # Many fields in a short window scroll; rows are never squeezed.
    loaded.show()
    loaded.resize(loaded.width(), 1)
    qt.processEvents()
    assert all(e.height() >= e.minimumSizeHint().height() for e in loaded.field_edits.values())
    assert loaded._map_scroll.verticalScrollBar().maximum() > 0
    loaded.resize(loaded.width(), 1000)
    qt.processEvents()
    assert loaded._map_scroll.verticalScrollBar().maximum() == 0  # All rows fit when there is room.
    with patch.object(app, "anki", side_effect=RuntimeError("model was not found: Gone")):
        loaded._on_model_changed("Gone")
    assert not loaded.field_edits and "model was not found" in loaded.status_lbl.text()
    loaded._on_results(data)
    loaded.results_list.item(1).setCheckState(Qt.CheckState.Checked)
    with patch.object(app, "anki", side_effect=goethe):
        loaded._on_model_changed("Goethe")
    loaded.field_edits["en_note"].setText("  ")
    with patch.object(app, "save_config") as save, patch.object(app, "PreviewDialog") as dialog_type:
        loaded._open_preview()  # Every field skipped: hint instead of an empty popup.
        dialog_type.assert_not_called()
        save.assert_not_called()
    assert "Field Mapping" in loaded.status_lbl.text()
    loaded.close()

    # Config is UTF-8; files saved in the Windows ANSI code page still load.
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / ".dict_anki.json"
        path.write_bytes('{"deck": ".Persönlich"}'.encode("cp1252"))
        with patch.object(integrations, "CONFIG_PATH", path), \
                patch.object(integrations.locale, "getpreferredencoding", return_value="cp1252"):
            assert integrations.load_config() == {"deck": ".Persönlich"}
            integrations.save_config({"deck": ".Persönlich", "model": "Ελληνικά"})  # Not cp1252.
            assert '"Ελληνικά"' in path.read_bytes().decode("utf-8")
            assert integrations.load_config()["model"] == "Ελληνικά"
    print("Glosbe parser, copy, field templates, card colours, editable HTML preview/media, "
          "Anki payload checks passed")


if __name__ == "__main__":
    check()
