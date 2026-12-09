"""The Insert form: a card typed by hand, for a word Glosbe lacks or content of
your own. It has an input for each @variable the Field Mapping uses, in the order
they first appear. @Audio has none (no row): it speaks the variable before it,
in the voice and speed saved in the preview's Settings. Text inputs are rich
text (rich_text.py: formatting, pasting with the source's formatting, pictures)
until their "Rich text" switch is turned off. @Image is one line of rich text:
pictures pasted, dropped or opened from a file, shown as a thumbnail and title,
and text. Preview opens the usual Preview & Add."""
import math
from urllib.parse import quote

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QTextCharFormat, QTextCursor
from PyQt6.QtWidgets import (
    QAbstractButton, QApplication, QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from cards import manual_card, tokens_used
from glosbe import GLOSBE_URL
from rich_text import BAR_STYLE, FormatBar, Pictures, RichTextEdit, card_items, items_html, plain_text
from widgets import primary

_GREY = "color: #888; font-size: 11px;"
_RED = "color: #f48771; font-size: 11px;"
# Inputs of several lines, with what each line is.
_MULTILINE = {
    "German Sentence": "One German sentence per line",
    "English word": "One meaning per line",
    "English Sentence": "One English sentence per line",
    "Declension": "The forms, a line each",
}
_PLACEHOLDERS = {
    "German word": "e.g. der Tisch | die Tische",
    "Link": "https://…  (empty: the German word's Glosbe page)",
    "Image": "Paste or drop a picture, or 🖼",
}
_BOLD = {"German word", "English word"}   # bold on the card when typed as plain text
_ONE_LINE = 40   # a one-line input's height (px)


class Switch(QAbstractButton):
    """A labelled on/off switch (click it, or Space when focused)."""
    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def sizeHint(self) -> QSize:
        metrics = self.fontMetrics()
        return QSize(36 + metrics.horizontalAdvance(self.text()) + 2, max(18, metrics.height() + 2))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        height = 16.0
        top = (self.height() - height) / 2
        track = QRectF(1, top, 28, height)
        painter.setPen(QColor("#4aa3ff") if self.hasFocus() else Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#0078d4" if self.isChecked() else "#555555"))
        painter.drawRoundedRect(track, height / 2, height / 2)
        knob = height - 4
        left = track.right() - knob - 2 if self.isChecked() else track.left() + 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("white"))
        painter.drawEllipse(QRectF(left, top + 2, knob, knob))
        painter.setPen(QColor("#d4d4d4" if self.isEnabled() else "#555555"))
        painter.drawText(QRectF(36, 0, self.width() - 36, self.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())


class TextInput(QWidget):
    """A variable's input. `kind` "switch": rich text with a format bar (by
    default, user request), or plain text while its `switch` is off; "plain":
    plain text only (a URL); "rich": one line of rich text only, its pictures as
    thumbnail-and-title chips, a 🖼 button beside it and no format bar (@Image).
    Switching keeps the text: plain drops the formatting and pictures, which
    come back if switched on again with the text unchanged. The word and
    meanings are bold as plain text, so their rich text starts bold.
    `pictures` is the form's, shared by its inputs."""
    def __init__(self, token: str, kind: str = "switch", pictures: Pictures | None = None, parent=None):
        super().__init__(parent)
        self.multiline = token in _MULTILINE
        self.bold = token in _BOLD
        self.rich_only = kind == "rich"
        placeholder = _MULTILINE.get(token) or _PLACEHOLDERS.get(token, "")
        if self.multiline:
            self.plain = QPlainTextEdit()
            self.plain.setTabChangesFocus(True)
            self.plain.setFixedHeight(84)
        else:
            self.plain = QLineEdit()
        self.plain.setPlaceholderText(placeholder)
        self.rich = RichTextEdit(pictures, compact=self.rich_only)
        self.rich.setPlaceholderText(placeholder)
        self.rich.setFixedHeight(84 if self.multiline else _ONE_LINE)
        self.bar = FormatBar(self.rich)
        self.picture_btn: QToolButton | None = None
        self.note = QLabel()   # what a paste or picture couldn't bring in
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.note.setStyleSheet(_RED)
        self.note.hide()
        self.rich.problem.connect(self._show_problem)
        self.switch = Switch("Rich text") if kind == "switch" else None
        self._kept: tuple[str, str] | None = None   # (plain text, rich HTML) when switched off
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self.bar)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.rich, 1)
        if self.rich_only:
            self.picture_btn = QToolButton()
            self.picture_btn.setText("🖼")
            self.picture_btn.setToolTip("Insert a picture from this computer (or paste or drop one)")
            self.picture_btn.setStyleSheet(BAR_STYLE)
            self.picture_btn.setFixedSize(_ONE_LINE, _ONE_LINE)
            self.picture_btn.clicked.connect(self.rich.choose_picture)
            row.addWidget(self.picture_btn, 0, Qt.AlignmentFlag.AlignTop)
            # One line; taller only when its pictures and text need more.
            self.rich.document().documentLayout().documentSizeChanged.connect(self._fit_height)
        layout.addLayout(row)
        layout.addWidget(self.plain)
        layout.addWidget(self.note)
        if self.switch:
            self.switch.setToolTip("Rich text: formatting, pictures, and pasting keeps the source's formatting "
                                   "(Ctrl+Shift+V pastes plain text). Off: plain text")
            self.switch.setChecked(True)   # before connecting: building the form moves no focus
            self.switch.toggled.connect(self._switch)
        self.bar.hide()   # shown only while typing in this input (user request)
        if self.is_rich():
            self.plain.hide()
            self._seed("")
        else:
            self.rich.hide()
        QApplication.instance().focusChanged.connect(self._on_focus)

    def _on_focus(self, _old, new):
        """The format bar shows above the input being typed in, not above every
        one. Focus going elsewhere (a button, the colour dialog) leaves it as it is."""
        owner = new
        while owner is not None and not isinstance(owner, TextInput):
            owner = owner.parentWidget()
        if owner is not None:
            self.bar.setVisible(new is self.rich and self.is_rich() and not self.rich_only)

    def _fit_height(self, *_):
        margins = self.rich.contentsMargins()   # border and padding
        needed = math.ceil(self.rich.document().size().height()) + margins.top() + margins.bottom()
        self.rich.setFixedHeight(max(_ONE_LINE, min(needed, 3 * _ONE_LINE)))

    def _show_problem(self, message: str):
        self.note.setText(message)
        self.note.setVisible(bool(message))

    def is_rich(self) -> bool:
        return self.rich_only or bool(self.switch and self.switch.isChecked())

    def editor(self) -> QWidget:
        """The widget typed in now."""
        return self.rich if self.is_rich() else self.plain

    def _plain_text(self) -> str:
        return self.plain.toPlainText() if self.multiline else self.plain.text()

    def text(self) -> str:
        """The text, without formatting or pictures."""
        return plain_text(self.rich.document()) if self.is_rich() else self._plain_text()

    def set_text(self, text: str):
        if self.is_rich():
            self._seed(text)
        elif self.multiline:
            self.plain.setPlainText(text)
        else:
            self.plain.setText(text)

    def value(self) -> str:
        """Plain text, or (rich) an item of HTML per line: a paragraph, list or table."""
        return "\n".join(card_items(self.rich.document())) if self.is_rich() else self._plain_text()

    def is_empty(self) -> bool:
        return not self.text().strip() and "<img" not in self.value()

    def _seed(self, text: str):
        """The rich editor holding `text` with the look it has as plain text."""
        self.rich.setPlainText(text)
        # setPlainText() keeps the old text's format at the cursor (an italic first word).
        look = QTextCharFormat()
        if self.bold:
            look.setFontWeight(QFont.Weight.Bold.value)
        cursor = self.rich.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.setCharFormat(look)
        self.rich.moveCursor(QTextCursor.MoveOperation.End)
        self.rich.setCurrentCharFormat(look)    # what is typed next, too

    def _switch(self, on: bool):
        if on:
            text = self._plain_text()
            if self._kept and self._kept[0] == text:
                self.rich.set_card_html(self._kept[1])
                self.rich.moveCursor(QTextCursor.MoveOperation.End)
            else:
                self._seed(text)
            self.plain.hide()
            self.bar.show()
            self.rich.show()
            self.rich.setFocus()
        else:
            kept = items_html(card_items(self.rich.document()))
            text = plain_text(self.rich.document())
            if self.multiline:
                self.plain.setPlainText(text)
            else:
                self.plain.setText(" ".join(text.split()))
            self._kept = (self._plain_text(), kept)
            self._show_problem("")
            self.bar.hide()
            self.rich.hide()
            self.plain.show()
            self.plain.setFocus()


def glosbe_link(word: str) -> str:
    """The Glosbe page of a typed German word: its singular, without the article."""
    words = word.split("|")[0].split()
    if len(words) > 1 and words[0].casefold() in ("der", "die", "das"):
        words = words[1:]
    return GLOSBE_URL + quote(" ".join(words), safe="") if words else ""


class InsertDialog(QDialog):
    """An input for each @variable the templates use. Preview calls
    `open_preview(card, parent)`, which shows the card in Preview & Add and is
    true once the note was added; the form then closes, and otherwise stays as
    typed. The card's "media" are the pictures its inputs show."""
    def __init__(self, templates: dict[str, str], open_preview, parent=None):
        super().__init__(parent)
        self.tokens = tokens_used(templates.values())
        self.inputs: dict[str, TextInput] = {}
        self.pictures = Pictures()
        self._open_preview = open_preview
        self._build_ui()

    def _build_ui(self):
        self.setWindowTitle("Insert a card")
        self.setMinimumWidth(560)
        vbox = QVBoxLayout(self)
        vbox.setSpacing(12)
        vbox.setContentsMargins(18, 18, 18, 18)
        intro = QLabel("An input for each @variable your Field Mapping uses. Empty inputs leave their "
                       "variable empty. Rich text keeps the formatting of what you paste, pictures included "
                       "(Ctrl+Shift+V: plain text). Preview shows the card before it is added.")
        intro.setWordWrap(True)
        intro.setStyleSheet(_GREY)
        vbox.addWidget(intro)

        content = QWidget()
        content.setObjectName("insertForm")
        form = QFormLayout(content)
        form.setSpacing(10)
        form.setContentsMargins(0, 0, 6, 0)
        for token in self.tokens:
            if token == "Audio":   # nothing to type: it speaks the variable before it
                continue
            label = QLabel(f"@{token}")
            kind = "plain" if token == "Link" else "rich" if token == "Image" else "switch"
            field = TextInput(token, kind, self.pictures)
            self.inputs[token] = field
            if field.switch:
                # The switch sits under the variable's name.
                column = QWidget()
                stack = QVBoxLayout(column)
                stack.setContentsMargins(0, 0, 0, 0)
                stack.setSpacing(6)
                stack.addWidget(label)
                stack.addWidget(field.switch)
                stack.addStretch()
                label = column
            form.addRow(label, field)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("#qt_scrollarea_viewport, #insertForm { background: transparent; }")
        scroll.setWidget(content)
        vbox.addWidget(scroll, 1)
        if self.inputs:
            next(iter(self.inputs.values())).editor().setFocus()

        self._status = QLabel()
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setStyleSheet(_RED)
        vbox.addWidget(self._status)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("Cancel")
        cancel.setMinimumHeight(34)
        cancel.clicked.connect(self.reject)
        self.preview_btn = QPushButton("Preview")
        self.preview_btn.setMinimumHeight(34)
        self.preview_btn.setFixedWidth(110)
        primary(self.preview_btn)
        self.preview_btn.clicked.connect(self._on_preview)
        buttons.addWidget(cancel)
        buttons.addSpacing(6)
        buttons.addWidget(self.preview_btn)
        vbox.addLayout(buttons)
        hint = self.sizeHint()
        avail = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        self.resize(max(hint.width(), 620), min(hint.height() + 40, int(avail.height() * 0.85)))

    def values(self) -> dict[str, str]:
        """What was typed for each variable (a rich input's as an item of HTML per
        line); an empty @Link is the German word's Glosbe page."""
        values = {token: field.value() for token, field in self.inputs.items()}
        if "Link" in values and not values["Link"].strip():
            word = self.inputs["German word"].text() if "German word" in self.inputs else ""
            values["Link"] = glosbe_link(word)
        return values

    def rich_tokens(self) -> set[str]:
        return {token for token, field in self.inputs.items() if field.is_rich()}

    def media(self, values: dict[str, str]) -> dict[str, bytes]:
        """The pictures the values show, which Add stores in Anki."""
        html = "".join(values.values())
        return {name: data for name, data in self.pictures.data.items() if name in html}

    def _on_preview(self):
        if all(field.is_empty() for token, field in self.inputs.items() if token != "Link"):
            self._status.setText("Fill in at least one input")
            return
        self._status.setText("")
        values = self.values()
        card = manual_card(values, self.rich_tokens())
        card["media"] = self.media(values)
        if self._open_preview(card, self):
            self.accept()
