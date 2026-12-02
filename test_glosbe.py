"""Offline check: QT_QPA_PLATFORM=offscreen venv/bin/python test_glosbe.py"""
import os
from unittest.mock import patch, call

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import requests
from bs4 import BeautifulSoup
from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import QApplication, QLabel
from PyQt6.QtTest import QTest

import app
import glosbe
import preview as preview_module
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


def check():
    soup = BeautifulSoup(HTML, "html.parser")
    results = glosbe._parse_results(soup, "Eingang")
    assert [r["english"] for r in results] == ["entrance", "entry", "access"]
    assert results[0]["content"] == CONTENT
    assert results[2]["content"] == "access"
    assert results[0]["german_word"] == "der Eingang"
    assert results[0]["german_pos"] == "noun"
    assert "[..]" not in results[1]["html"]
    assert "wiktionary" not in results[0]["html"]
    assert '<strong>Eingang</strong>' in results[0]["html"]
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

    qt = QApplication.instance() or QApplication([])
    with patch.object(app, "load_config", return_value={}), patch.object(app.MainWindow, "_populate_anki"):
        window = app.MainWindow()
    window.deck_combo.addItem("Test")
    with patch.object(app, "anki", return_value=["Front", "Back", "Grammar"]):
        window._on_model_changed("Basic")
    window.field_combos["Front"].setCurrentText("German word")
    window.field_combos["Back"].setCurrentText("English translation")
    window.field_combos["Grammar"].setCurrentText("Declension")
    window._on_results(data)
    assert window.results_list.count() == 4
    assert not window.findChildren(widgets.HtmlView)  # Declension belongs only in popup.
    first = window.results_list.item(1)
    assert first.text() == CONTENT
    first.setCheckState(Qt.CheckState.Checked)
    assert window.preview_btn.isEnabled()
    assert noun in window._mapping_examples["Front"].text()
    assert "Front ←" in window._mapping_examples["Front"].text()
    window._filter_edit.setText("entry")
    assert window.results_list.item(1).text().startswith("entry noun")
    assert first.checkState() == Qt.CheckState.Checked
    window._copy_rows(window._checked_items())
    assert qt.clipboard().text() == noun + " (noun) → " + CONTENT
    window._filter_edit.clear()
    window.show()
    qt.processEvents()
    assert not window.grab().isNull()  # Exercise rich item delegate painting.

    window.results_list.item(2).setCheckState(Qt.CheckState.Checked)
    with patch.object(app, "save_config"), patch.object(app, "PreviewDialog") as dialog_type:
        window._open_preview()
        card = dialog_type.call_args.kwargs["card"]
        assert card["german"] == noun + " (noun)"
        assert dialog_type.call_args.kwargs["audio_text"] == noun
        assert "entrance" in card["english_html"] and "entry" in card["english_html"]
        assert card["english_html"].index("entrance") < card["english_html"].index("entry")
        assert "<hr>" not in card["english_html"] and "<br" not in card["english_html"]
        assert "Sie hat einen jungen Mann" in card["german_html"]
        assert "Der Eingang ist offen." in widgets.plain_html(card["german_html"])
        assert "Sie hat einen jungen Mann" not in card["english_html"]
        assert "text-align:center" in card["german_html"]
        assert 'href="https://glosbe.com/de/en/Eingang"' in card["german_html"]
        assert "[+]" in card["german_html"]

    mapping = {"Front": "German word", "Back": "English translation", "Grammar": "Declension"}
    with patch.object(app.PreviewDialog, "_start_workers"):
        preview = app.PreviewDialog(card, [], noun, "Test", "Basic", mapping)
    back = preview._field_edits["Back"]
    assert card["english_html"] in back.toPlainText()
    assert preview._field_text("Grammar") == declension
    assert any("Back" in label.text() and "English translation" in label.text() for label in preview.findChildren(QLabel))
    view = preview._field_views["Grammar"]
    assert "Eingängen" not in view.toPlainText()
    view._toggle(QUrl("section:0"))
    assert "Eingängen" in view.toPlainText()
    preview._refresh_preview()
    assert not preview._field_dirty
    edited = back.toPlainText() + '<p><em>Custom HTML</em> &amp; text</p>'
    back.setPlainText(edited)
    preview._refresh_preview()
    assert back.toPlainText() == edited
    assert "Back" in preview._field_dirty
    assert widgets.spoken_german(preview._field_text("Front")) == noun
    front = preview._field_text("Front")
    preview._field_edits["Front"].setPlainText(front.replace("<b>", "<b><i>", 1).replace("</b>", "</i></b>", 1))
    preview._audio_data = b"audio"
    preview._sync_sound_tags()
    assert widgets.spoken_german(preview._field_text("Front")) == noun
    assert "<!-- pronunciation -->[sound:" in preview._field_text("Front")
    assert preview._field_text("Front").index("[sound:") < preview._field_text("Front").index("Sie hat")
    preview._audio_data = None
    preview._sync_sound_tags()
    assert "[sound:" not in preview._field_text("Front")
    with patch.object(preview_module, "anki", return_value=1) as anki:
        preview._on_add()
        note = anki.call_args.kwargs["note"]
        assert note["fields"]["Back"] == edited  # Native HTML, not escaped markup.
        assert note["fields"]["Grammar"] == declension
        assert note["tags"] == ["glosbe"]
    preview.close()
    with patch.object(app.PreviewDialog, "_start_workers"):
        combined = app.PreviewDialog(card, data["images"], noun, "Test", "Basic",
                                     {"Front": "German word", "Back": "English translation", "Image": "Image"})
    assert card["english_html"] in combined._field_text("Back")
    assert declension not in combined._field_text("Back")
    assert declension in combined._field_text("Front")
    combined.show()
    qt.processEvents()
    image_scroll = combined._img_btns[0].parentWidget().parentWidget().parentWidget()
    assert image_scroll.height() == 118  # Main content height must never resize image strip.
    assert not combined.grab().isNull()
    with patch.object(widgets.QDesktopServices, "openUrl") as open_url:
        combined._field_views["Front"]._toggle(QUrl("https://glosbe.com/de/en/Eingang"))
        open_url.assert_called_once()
        combined._field_views["Front"]._toggle(QUrl("file:///etc/passwd"))
        assert open_url.call_count == 1
    assert combined._selected_img_idx() is None
    assert combined._field_text("Image") == ""
    with patch.object(preview_module, "anki", return_value=1) as anki, patch.object(preview_module, "store_anki_media") as store:
        combined._on_add()
        assert anki.call_args.kwargs["note"]["fields"]["Image"] == ""
        store.assert_not_called()
    combined.show()
    combined._img_btns[0].click()
    assert combined._selected_img_idx() == 0
    assert combined._field_text("Image").startswith('<img src="')
    combined._no_image_btn.click()
    assert combined._selected_img_idx() is None
    assert combined._field_text("Image") == ""
    combined._img_btns[0].click()
    with patch.object(preview_module, "anki", return_value=1) as anki, patch.object(preview_module, "store_anki_media"):
        combined._img_data[0] = b"image"
        combined._on_add()
        assert anki.call_count == 1
        fields = anki.call_args.kwargs["note"]["fields"]
        assert "Sie hat einen jungen Mann" in fields["Front"]
        assert "doorway" in fields["Back"] and "entrance" in fields["Back"]
        assert fields["Image"].startswith('<img src="dict_anki_glosbe_img_')
    combined.close()
    window.close()

    # Repeated resize used to re-enter setHtml() and append the whole document.
    with patch.object(app.PreviewDialog, "_start_workers"):
        dialog = app.PreviewDialog(card, data["images"], noun, "Test", "Basic",
                                   {"Front": "German word", "Back": "English translation"})
    dialog.show()
    qt.processEvents()
    with patch.object(dialog, "_on_play"):
        dialog._on_audio_ready(b"audio")
    front_view = dialog._field_views["Front"]
    back_view = dialog._field_views["Back"]
    assert "Sie hat" not in front_view.toPlainText()
    assert "She saw" not in back_view.toPlainText()
    assert "Eingängen" not in front_view.toPlainText()
    assert front_view.toPlainText().count("Beispielsätze") == 1
    assert front_view.toPlainText().count("Noun declension") == 1
    assert back_view.toPlainText().count("entrance noun") == 1
    front_view._toggle(QUrl("section:0"))
    assert "Sie hat" in front_view.toPlainText()
    assert "Eingängen" not in front_view.toPlainText()  # Grammar toggle independent.
    front_view._toggle(QUrl("section:1"))
    assert "Eingängen" in front_view.toPlainText()
    back_view._toggle(QUrl("section:0"))
    assert "She saw" in back_view.toPlainText()
    assert "The entry is open." not in back_view.toPlainText()
    back_view._toggle(QUrl("section:1"))
    assert "The entry is open." in back_view.toPlainText()
    assert "\n\n" not in back_view.toPlainText().replace("​", "")
    expected = {field: view.toPlainText() for field, view in dialog._field_views.items()}
    original = {field: dialog._field_text(field) for field in dialog._field_views}
    for i in range(40):
        dialog.resize(520 + i * 9, 600 + i * 3)
        dialog._refresh_preview()
        dialog._sync_sound_tags()
        qt.processEvents()
        for field, view in dialog._field_views.items():
            assert view.toPlainText() == expected[field], (i, field, view.toPlainText())
            assert dialog._field_text(field) == original[field]
    assert dialog._field_text("Front").count("Noun declension") == 1
    assert "Noun declension" not in dialog._field_text("Back")
    with patch.object(preview_module, "anki", return_value=1) as anki, patch.object(preview_module, "store_anki_media"):
        dialog._img_data[0] = b"image"
        dialog._on_add()
        fields = anki.call_args.kwargs["note"]["fields"]
        assert fields == original
        assert fields["Front"].count("[sound:") == 1
        assert "<details>" in fields["Front"] and "<details>" in fields["Back"]
        assert "<details open" not in fields["Front"] + fields["Back"]
    dialog.close()

    # Direct rich-text editing must preserve hidden sections, links, and audio markers.
    with patch.object(app.PreviewDialog, "_start_workers"):
        editable = app.PreviewDialog(card, data["images"], noun, "Test", "Basic",
                                    {"Front": "German word", "Back": "English translation", "Image": "Image"})
    editable.show()
    qt.processEvents()
    front = editable._field_views["Front"]
    back = editable._field_views["Back"]
    assert not front.isReadOnly() and not back.isReadOnly()
    front.moveCursor(QTextCursor.MoveOperation.Start)
    front.insertPlainText("Edited ")
    assert "Front" in editable._field_dirty
    assert "Sie hat" in editable._field_text("Front")
    assert "Noun declension" in editable._field_text("Front")
    assert widgets.spoken_german(editable._field_text("Front")) == "Edited " + noun
    assert "<!-- pronunciation -->" in editable._field_text("Front")
    front._toggle(QUrl("section:0"))
    cursor = front.document().find("Sie hat")
    assert not cursor.isNull()
    cursor.insertText("Geänderter Satz")
    front._toggle(QUrl("section:0"))
    front._toggle(QUrl("section:0"))
    assert "Geänderter Satz" in front.toPlainText()
    front._toggle(QUrl("section:1"))
    cursor = front.document().find("Eingängen")
    cursor.insertText("Edited dative")
    assert "Edited dative" in editable._field_text("Front")
    back._toggle(QUrl("section:0"))
    cursor = back.document().find("She saw")
    cursor.insertText("Edited English")
    assert "The entry is open." in editable._field_text("Back")  # Still hidden, not discarded.
    assert "Edited English" in editable._field_text("Back")
    raw = editable._field_text("Back").replace("doorway", "Edited definition")
    editable._field_edits["Back"].setPlainText(raw)
    assert "Edited definition" in back.toPlainText()
    editable._img_data[0] = b"image"
    editable._img_btns[0].click()
    editable._no_image_btn.click()
    with patch.object(editable, "_on_play"):
        editable._on_audio_ready(b"audio")
    assert "Geänderter Satz" in editable._field_text("Front")
    assert editable._field_text("Front").count("[sound:") == 1
    assert editable._field_text("Front").count("Noun declension") == 1
    assert "section:" not in editable._field_text("Front") + editable._field_text("Back")
    with patch.object(preview_module, "anki", return_value=1) as anki, patch.object(preview_module, "store_anki_media") as store:
        editable._on_add()
        fields = anki.call_args.kwargs["note"]["fields"]
        assert "Geänderter Satz" in fields["Front"]
        assert "Edited English" in fields["Back"]
        assert fields["Image"] == ""
        assert store.call_count == 1  # Audio only; image deliberately skipped.
    editable.close()
    # Copy dynamic content without making application instructions selectable.
    assert window._word_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    window._word_label.setSelection(0, 3)
    QTest.keyClick(window._word_label, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert qt.clipboard().text() == window._word_label.text()[:3]
    deck_edit = window.deck_combo.lineEdit()
    deck_edit.selectAll()
    QTest.keyClick(deck_edit, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert qt.clipboard().text() == window.deck_combo.currentText()
    assert not window.status_lbl.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    from cards import example_sentences
    english_examples = BeautifulSoup(example_sentences(["First sentence.", "Second sentence."], "en"), "html.parser")
    assert len(english_examples.select("p")) == 1
    assert english_examples.p.get_text() == "First sentence. Second sentence."

    # Ctrl+Z/redo work even after collapse toggles, HTML-tab changes, media updates.
    with patch.object(app.PreviewDialog, "_start_workers"):
        history = app.PreviewDialog(card, data["images"], noun, "Test", "Basic",
                                   {"Front": "German word", "Back": "English translation", "Image": "Image"})
    history.show()
    qt.processEvents()
    rich = history._field_views["Front"]
    raw = history._field_edits["Front"]
    initial = history._field_text("Front")
    rich.setFocus()
    rich.moveCursor(QTextCursor.MoveOperation.Start)
    rich.insertPlainText("Undo me ")
    edited_html = history._field_text("Front")
    rich._toggle(QUrl("section:0"))
    QTest.keyClick(rich, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert history._field_text("Front") == initial
    QTest.keyClick(rich, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert history._field_text("Front") == edited_html
    raw.moveCursor(QTextCursor.MoveOperation.End)
    raw.insertPlainText("<p>HTML edit</p>")
    assert "HTML edit" in rich.toPlainText()
    QTest.keyClick(raw, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert history._field_text("Front") == edited_html
    QTest.keyClick(rich, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert history._field_text("Front") == initial
    QTest.keyClick(rich, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    assert history._field_text("Front") == edited_html
    history._img_btns[0].click()
    history._no_image_btn.click()
    QTest.keyClick(rich, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert history._field_text("Front") == initial
    QTest.keyClick(rich, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
    with patch.object(history, "_on_play"):
        history._on_audio_ready(b"audio")
    raw.moveCursor(QTextCursor.MoveOperation.End)
    raw.insertPlainText("<p>After audio</p>")
    QTest.keyClick(raw, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert "After audio" not in history._field_text("Front")
    assert "Undo me" in history._field_text("Front")
    assert history._field_text("Front").count("[sound:") == 1
    history.close()
    print("Glosbe parser, copy, undo/redo, compact meanings, popup/media, Anki payload checks passed")


if __name__ == "__main__":
    check()
