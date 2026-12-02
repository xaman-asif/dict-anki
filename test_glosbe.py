"""Offline check: QT_QPA_PLATFORM=offscreen venv/bin/python test_glosbe.py"""
import os
import pathlib
import tempfile
from unittest.mock import patch, call
from urllib.parse import urlparse

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import requests
from bs4 import BeautifulSoup
from PyQt6.QtCore import Qt, QPoint, QUrl, QBuffer, QIODevice
from PyQt6.QtGui import QColor, QImage, QPixmap, QTextDocument
from PyQt6.QtWidgets import QApplication, QFormLayout, QLabel, QStyle, QStyleOptionViewItem, QTabWidget
from PyQt6.QtTest import QTest

import app
import cards
import glosbe
import integrations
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
    lines = cards.render_field("@German word @Audio\n@German Sentence", eingang, sounds={("de", spoken_word): "w.mp3"})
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
    assert cards.field_audio("@Audio", eingang) == [("de", spoken)]
    assert cards.field_audio("@English word @Audio @German Sentence @Image @Audio", eingang) == [
        ("en", "entrance, entry"), ("de", "Sie hat einen jungen Mann am Eingang gesehen. Der Eingang ist offen.")]
    assert cards.render_field("@Audio", eingang) == ""  # Not generated yet: nothing to send.
    with_sound = cards.render_field("@German word @Audio @Link", eingang, sounds={("de", spoken): "word.mp3"})
    assert with_sound.count("[sound:word.mp3]") == 1 and with_sound.index("[sound:") < with_sound.index("[+]")
    # /@ shows nothing, but the @Audio after it speaks that content: sound only.
    assert cards.parse_template("/@German Sentence @Audio") == [
        ("silent", "German Sentence"), ("text", " "), ("token", "Audio")]
    sentences = ("de", "Sie hat einen jungen Mann am Eingang gesehen. Der Eingang ist offen.")
    assert cards.field_audio("/@German Sentence @Audio", eingang) == [sentences]
    assert cards.render_field("/@German Sentence @Audio", eingang, sounds={sentences: "s.mp3"}) == (
        '<div style="text-align:center;color:black">[sound:s.mp3]</div>')
    assert cards.render_field("/@English word", eingang) == ""
    assert cards.field_audio("/@English word @Audio", eingang) == [("en", "entrance, entry")]
    assert cards.field_audio("@German word /@Audio", eingang) == []   # A silenced @Audio is no clip.
    assert cards.audio_filename("en", "Hand") != cards.audio_filename("de", "Hand")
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
    assert app._plain_selection("a\u2029b\ufdd0c\ufdd1\u2029") == "a\nb\nc"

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
        assert save.call_args.args[0]["templates"][kwargs["model"]] == kwargs["templates"]
        assert "entrance" in card["english_html"] and "entry" in card["english_html"]
        assert card["english_html"].index("entrance") < card["english_html"].index("entry")
        assert "<hr>" not in card["english_html"] and "<br/><br/>" not in card["english_html"]  # no gaps
        assert card["german_sentences"] == ["Sie hat einen jungen Mann am <strong>Eingang</strong> gesehen.",
                                            "Der Eingang ist offen."]
        assert "Sie hat einen jungen Mann" not in card["english_html"]
        assert 'href="https://glosbe.com/de/en/Eingang"' in card["link_html"] and "[+]" in card["link_html"]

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
    sound = cards.audio_filename("de", spoken)
    assert sound == "google-234263bd-240e2ee1-c767bdc2-b3e92d75-1207f5a7.mp3"  # Same naming as before.
    assert preview._requests == [("de", spoken)]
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
        preview._on_audio_ready("de", spoken, b"mp3")
        preview._on_audio_ready("de", spoken, b"mp3")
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
        ("en", "She saw a young man at the entrance. The entry is open.")]
    with patch.object(app.PreviewDialog, "_start_workers"):
        english = app.PreviewDialog(card, [], "Test", "Basic", {"Back": "@English word @Audio", "Front": "@Audio"})
    assert english._requests == [("de", spoken), ("en", "entrance, entry")]  # The word's own first.
    assert english._audio_lbl.text() == "Generating audio…"
    english.close()
    with patch.object(app.PreviewDialog, "_start_workers"):
        silent = app.PreviewDialog(card, [], "Test", "Basic", {"Back": "@English word"})
    assert silent._requests == [] and "No @Audio" in silent._audio_lbl.text()
    silent.close()
    got = []
    with patch.object(preview_module, "tts_audio", return_value=b"mp3") as tts:
        worker = preview_module.AudioWorker([("en", "entrance, entry")])
        worker.ready.connect(lambda *clip: got.append(clip))
        worker.start()
        worker.wait()
        qt.processEvents()
    tts.assert_called_once_with("entrance, entry", "en")
    assert got == [("en", "entrance, entry", b"mp3")]
    with patch("gtts.gTTS") as gtts:
        integrations.tts_audio("entrance", "en")
    assert gtts.call_args.kwargs["lang"] == "en"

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
