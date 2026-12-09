#!/usr/bin/env python3
"""Glosbe → Anki main window and desktop entry point."""
import difflib
from html import escape
import math
import pathlib
import re
import struct
import sys
import unicodedata

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QDialog, QWidget, QVBoxLayout, QHBoxLayout,
    QFormLayout, QLabel, QLineEdit, QPushButton, QListWidget, QListWidgetItem,
    QComboBox, QGroupBox, QSizePolicy, QFrame, QMenu, QStyledItemDelegate, QStyle,
    QStyleOptionViewItem,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QSize, QRect, QBuffer, QIODevice, QEvent
from PyQt6.QtGui import (
    QPixmap, QIcon, QPainter, QFont, QBrush, QColor, QShortcut, QKeySequence, QTextDocument,
)

from cards import (
    LEGACY_OPTIONS, TOKEN_HELP, card_pair, combine_meanings, field_audio, render_field, shown_fields,
    upgrade_template,
)
from glosbe import fetch_search
from insert_form import InsertDialog
from integrations import anki, load_config, save_config
from preview import PreviewDialog
from widgets import ContentLabel, FitScrollArea, TemplateEdit, plain_html, primary

APP_STYLE = """
    QMainWindow, QDialog, QWidget {
        background-color: #1e1e1e;
        color: #d4d4d4;
    }
    QGroupBox {
        border: 1px solid #3c3c3c;
        border-radius: 6px;
        margin-top: 10px;
        background-color: #252526;
        font-weight: bold;
        color: #cccccc;
    }
    QGroupBox::title {
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 4px;
        color: #9cdcfe;
    }
    QListWidget {
        border: 1px solid #3c3c3c;
        border-radius: 4px;
        background-color: #252526;
        color: #d4d4d4;
        alternate-background-color: #2a2a2a;
    }
    QListWidget::item { padding: 5px 8px; }
    QListWidget::item:selected { background-color: #094771; color: #ffffff; }
    QLineEdit, QPlainTextEdit {
        border: 1px solid #3c3c3c;
        border-radius: 4px;
        padding: 4px 8px;
        background-color: #3c3c3c;
        color: #d4d4d4;
        font-size: 14px;
    }
    QLineEdit:focus, QPlainTextEdit:focus { border-color: #0078d4; }
    QPushButton {
        border: 1px solid #3c3c3c;
        border-radius: 4px;
        padding: 4px 10px;
        background-color: #3c3c3c;
        color: #d4d4d4;
    }
    QPushButton:hover  { background-color: #505050; }
    QPushButton:disabled { color: #555555; }
    QPushButton[class="primary"] {
        background-color: #0078d4;
        color: white;
        font-weight: bold;
        border-color: #005a9e;
    }
    QPushButton[class="primary"]:hover    { background-color: #106ebe; }
    QPushButton[class="primary"]:disabled {
        background-color: #2a2a2a;
        color: #555555;
        border-color: #333333;
    }
    QComboBox {
        border: 1px solid #3c3c3c;
        border-radius: 4px;
        padding: 3px 6px;
        background-color: #3c3c3c;
        color: #d4d4d4;
    }
    QComboBox::drop-down { border: none; width: 18px; }
    QComboBox QAbstractItemView {
        background-color: #252526;
        color: #d4d4d4;
        selection-background-color: #094771;
        border: 1px solid #3c3c3c;
    }
    QScrollArea { border: none; background: transparent; }
    QScrollBar:vertical {
        background: #1e1e1e; width: 8px; border: none;
    }
    QScrollBar::handle:vertical {
        background: #424242; border-radius: 4px; min-height: 20px;
    }
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
    QScrollBar:horizontal {
        background: #1e1e1e; height: 8px; border: none;
    }
    QScrollBar::handle:horizontal {
        background: #424242; border-radius: 4px; min-width: 20px;
    }
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
    QLabel { color: #d4d4d4; }
    QMenu { background-color: #252526; border: 1px solid #3c3c3c; padding: 4px 0; }
    QMenu::item { padding: 5px 24px; }
    QMenu::item:selected { background-color: #094771; color: #ffffff; }
    QMenu::item:disabled { color: #555555; }
"""

def _fold(text: str) -> str:
    """Lowercase and drop accents so 'tur' matches 'Tür'; ß → ss."""
    text = unicodedata.normalize("NFKD", text.casefold().replace("ß", "ss"))
    return "".join(c for c in text if not unicodedata.combining(c))


def _fuzzy_token_score(tok: str, text: str) -> float | None:
    """Score one query token against folded text; None = no match.
    Substring > in-order letters (e.g. 'tsch' in 'tisch') > close typo ('tabel')."""
    pos = text.find(tok)
    if pos >= 0:
        at_word_start = pos == 0 or not text[pos - 1].isalnum()
        end = pos + len(tok)
        whole_word = at_word_start and (end == len(text) or not text[end].isalnum())
        return 100 + 20 * at_word_start + 30 * whole_word

    words = re.findall(r"\w+", text)

    # Letters in order within one word; fewer gaps score higher
    best = None
    for word in words:
        i, last, gaps = 0, -1, 0
        for j, c in enumerate(word):
            if i < len(tok) and c == tok[i]:
                gaps += j - last - 1 if last >= 0 else 0
                last, i = j, i + 1
        if i == len(tok):
            best = max(best or 0, 90 - 5 * gaps)
    if best is not None:
        return max(40, best)

    # Typo tolerance against each word (and the same-length prefix of each word)
    if len(tok) >= 3:
        ratio = max((difflib.SequenceMatcher(None, tok, cand).ratio()
                     for word in words for cand in (word, word[:len(tok)])), default=0)
        if ratio >= 0.75:
            return 30 * ratio
    return None


def _fuzzy_score(query: str, text: str) -> float | None:
    """Every whitespace-separated token in the query must match."""
    tokens = _fold(query).split()
    if not tokens:
        return None
    text = _fold(text)
    total = 0.0
    for tok in tokens:
        sc = _fuzzy_token_score(tok, text)
        if sc is None:
            return None
        total += sc
    return total


_ORDER_ROLE = Qt.ItemDataRole.UserRole + 1   # original position, to restore order
_COLOR_ROLE = Qt.ItemDataRole.UserRole + 2   # original ForegroundRole (None = default), to undo dimming


class SearchWorker(QThread):
    """Fetches Glosbe only — results appear immediately."""
    finished = pyqtSignal(dict)
    error    = pyqtSignal(str)

    def __init__(self, word: str):
        super().__init__()
        self.word = word

    def run(self):
        try:
            self.finished.emit(fetch_search(self.word))
        except Exception as exc:
            self.error.emit(str(exc))


class AnkiLoader(QThread):
    """Deck and note type names, fetched after the window is shown: an
    unreachable AnkiConnect takes ~2 s per request to refuse on Windows."""
    loaded = pyqtSignal(list, list)
    failed = pyqtSignal(str)

    def run(self):
        try:
            self.loaded.emit(sorted(anki("deckNames")), sorted(anki("modelNames")))
        except Exception as exc:
            self.failed.emit(str(exc))


def _make_section_header(title: str) -> QListWidgetItem:
    item = QListWidgetItem(f"  {title}")
    item.setFlags(Qt.ItemFlag.NoItemFlags)
    item.setForeground(QBrush(QColor("#9cdcfe")))
    item.setBackground(QBrush(QColor("#1a1a1a")))
    f = item.font()
    f.setBold(True)
    item.setFont(f)
    return item


_TEXT_MARGIN = 4   # QTextDocument's default margin; row labels use the same


def _plain_selection(text: str) -> str:
    """QLabel.selectedText() marks paragraphs, frames and table cells with
    special characters; copy them as line breaks."""
    for mark in ("\u2029", "\u2028", "\ufdd0", "\ufdd1"):
        text = text.replace(mark, "\n")
    return re.sub(r"\n{2,}", "\n", text.replace("\xa0", " ")).strip("\n")


class _SelectableMeaning(QLabel):
    """A result row's text, selectable with the mouse. Clicking still makes the
    row current; Ctrl+C without a selection and right-click reach the list."""
    def __init__(self, view: QListWidget, item: QListWidgetItem, parent: QWidget):
        super().__init__(parent)
        self._view = view
        self._item = item
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setWordWrap(True)
        self.setMargin(_TEXT_MARGIN)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setCursor(Qt.CursorShape.IBeamCursor)
        self.setStyleSheet("background: transparent;")   # row colours show through

    def selected_plain_text(self) -> str:
        return _plain_selection(self.selectedText())

    def mousePressEvent(self, event):
        # Keep the clicked row current without scrolling it under the cursor.
        auto_scroll = self._view.hasAutoScroll()
        self._view.setAutoScroll(False)
        self._view.setCurrentItem(self._item)
        self._view.setAutoScroll(auto_scroll)
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            # Plain text, not the dark theme's colours. No selection: row copy.
            if self.hasSelectedText():
                QApplication.clipboard().setText(self.selected_plain_text())
            event.setAccepted(self.hasSelectedText())
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        event.ignore()   # the list's menu offers Copy for this selection


class _MeaningDelegate(QStyledItemDelegate):
    """Rich meaning rows with native checkboxes. Each row's text area is a
    selectable label (persistent editor); paint() only draws text without one."""
    @staticmethod
    def _html(index) -> str:
        brush = index.data(Qt.ItemDataRole.ForegroundRole)
        color = brush.color().name() if brush else "#d4d4d4"
        return f'<div style="color:{color}">{index.data(Qt.ItemDataRole.UserRole)["search_html"]}</div>'

    def _text_rect(self, option, index, rect: QRect | None = None) -> QRect:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.showDecorationSelected = True   # full text area, as for editors
        if rect is not None:
            opt.rect = rect
        widget = option.widget
        style = widget.style() if widget is not None else QApplication.style()
        return style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, widget)

    def _document(self, option, index, width: int) -> QTextDocument:
        document = QTextDocument()
        document.setDocumentMargin(_TEXT_MARGIN)
        document.setDefaultFont(option.font)
        document.setHtml(self._html(index))
        document.setTextWidth(width)
        return document

    def createEditor(self, parent, option, index):
        view = self.parent()
        return _SelectableMeaning(view, view.itemFromIndex(index), parent)

    def setEditorData(self, editor, index):
        html = self._html(index)
        if editor.text() != html:   # check-state changes must keep a selection
            editor.setText(html)

    def setModelData(self, editor, model, index):
        pass   # display only

    def eventFilter(self, obj, event):
        # Labels are never edited: no commit/close on focus-out or Tab/Escape.
        # (A close on focus-out makes Qt drop the next click on that row.)
        if isinstance(obj, _SelectableMeaning):
            return False
        return super().eventFilter(obj, event)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(self._text_rect(option, index))

    def paint(self, painter, option, index):
        if not index.data(Qt.ItemDataRole.UserRole):
            return super().paint(painter, option, index)
        self.initStyleOption(option, index)
        option.text = ""
        widget = option.widget
        widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, widget)
        if widget.indexWidget(index) is not None:
            return
        rect = self._text_rect(option, index)
        painter.save()
        painter.translate(rect.topLeft())
        self._document(option, index, rect.width()).drawContents(painter)
        painter.restore()

    def sizeHint(self, option, index):
        if not index.data(Qt.ItemDataRole.UserRole):
            return super().sizeHint(option, index)
        width = option.rect.width() or (option.widget.viewport().width() if option.widget else 400)
        frame = QRect(0, 0, max(width, 160), 10_000)
        text = self._text_rect(option, index, frame)
        height = math.ceil(self._document(option, index, text.width()).size().height())
        return QSize(frame.width(), height + frame.height() - text.height())


class _ResultsList(QListWidget):
    """Rows with a selectable label (a persistent editor) would otherwise skip
    the delegate's checkbox handling (click, Space) and pull keyboard focus
    into the label on every current-row change."""
    def edit(self, index, trigger=None, event=None):
        if trigger is None:   # public edit(index) slot
            return super().edit(index)
        if event is not None and index.isValid():
            option = QStyleOptionViewItem()
            self.initViewItemOption(option)
            option.rect = self.visualRect(index)
            if index == self.currentIndex():
                option.state |= QStyle.StateFlag.State_HasFocus
            if self.itemDelegate().editorEvent(event, self.model(), option, index):
                self.update(index)
                return True
        if isinstance(self.indexWidget(index), _SelectableMeaning):
            return False   # display only; keep focus where it is
        return super().edit(index, trigger, event)


def _row_copy_text(stored: dict) -> str:
    """Clipboard text includes the complete selected meaning block."""
    return f"{stored['german']} → {stored['english']}"


_TEMPLATE_HINT = ("Type <b>@</b> to choose what this field gets. What you type between tokens "
                  "appears between them: <b>@German word, @English word</b>; Enter starts a new line. "
                  "<b>/@</b> hides content but @Audio after it still speaks it "
                  "(<b>/@German Sentence @Audio</b> is sound only); <b>//</b> writes a /.")
_TEMPLATE_FORMAT = 2   # 2: text between tokens kept as typed; before, each token began a line
_WARNING_COLOR = "#d7ba7d"


def _sample_lines(html: str) -> list[str]:
    """A field's text lines for its hover sample; <details> as their summary, sounds as 🔊."""
    html = re.sub(r"(?is)<details\b[^>]*>\s*<summary\b[^>]*>(.*?)</summary>.*?</details>", r"<div>\1</div>", html)
    html = re.sub(r"\[sound:[^\]]*\]", "🔊", html)
    return [line.strip() for line in plain_html(html).splitlines() if line.strip()]


# ── Main Window ───────────────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config        = load_config()
        if self.config.get("template_format", 1) < _TEMPLATE_FORMAT:   # saved next time config is
            for model_templates in self.config.get("templates", {}).values():
                model_templates.update({field: upgrade_template(template)
                                        for field, template in model_templates.items()})
            self.config["template_format"] = _TEMPLATE_FORMAT
        self._search_data: dict = {}
        self._worker: SearchWorker | None = None
        self._anki_loader: AnkiLoader | None = None
        self.field_edits: dict[str, TemplateEdit] = {}
        self._field_labels: dict[str, QLabel] = {}
        self._samples: dict[str, str] = {}   # each field's hover sample, as one line
        self._shown_fields: set[str] | None = None   # None: card templates unknown
        self._card_templates: dict = {}

        self._debounce = QTimer()
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(600)
        self._debounce.timeout.connect(self._do_search)

        self._build_ui()
        self._size_to_screen()
        self._populate_anki()

        QShortcut(QKeySequence.StandardKey.Find, self, activated=self._show_filter)

    # ── UI ────────────────────────────────────────────────────────────────

    def _build_ui(self):
        self.setWindowTitle("Glosbe → Anki")
        # Width only: an explicit minimum height would override the layout's own
        # minimum, letting a short window crush the field mapping rows.
        self.setMinimumWidth(580)

        root = QWidget()
        self.setCentralWidget(root)
        vbox = QVBoxLayout(root)
        vbox.setSpacing(12)
        vbox.setContentsMargins(20, 20, 20, 20)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Type a German word to search…")
        self.search_edit.setMinimumHeight(38)
        self.search_edit.textChanged.connect(self._on_text_changed)
        vbox.addWidget(self.search_edit)

        self._word_label = ContentLabel("German-English dictionary")
        self._word_label.setTextFormat(Qt.TextFormat.PlainText)
        self._word_label.setWordWrap(True)
        self._word_label.setStyleSheet("font-weight: bold; color: #9cdcfe; margin-top: 2px;")
        vbox.addWidget(self._word_label)

        self.results_list = _ResultsList()
        self.results_list.setMinimumHeight(200)
        self.results_list.setAlternatingRowColors(True)
        self.results_list.setWordWrap(True)
        self.results_list.setItemDelegate(_MeaningDelegate(self.results_list))
        self.results_list.setSpacing(1)
        self.results_list.itemChanged.connect(self._refresh_btn)
        self.results_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.results_list.customContextMenuRequested.connect(self._on_results_context_menu)
        self.results_list.installEventFilter(self)   # Ctrl+C
        vbox.addWidget(self.results_list, 1)

        # Ctrl+F filter box, floating over the list's top-right corner
        self._filter_edit = QLineEdit(self.results_list)
        self._filter_edit.setPlaceholderText("Filter…")
        self._filter_edit.setFixedWidth(200)
        self._filter_edit.setClearButtonEnabled(True)
        self._filter_edit.setStyleSheet(
            "QLineEdit { background-color: #252526; border: 1px solid #0078d4; }")
        self._filter_edit.hide()
        self._filter_edit.textChanged.connect(self._apply_filter)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self._filter_edit,
                  context=Qt.ShortcutContext.WidgetShortcut, activated=self._hide_filter)
        self.results_list.viewport().installEventFilter(self)

        anki_box = QGroupBox("Anki")
        af = QFormLayout(anki_box)
        af.setSpacing(8)
        af.setContentsMargins(12, 10, 12, 10)

        self.deck_combo = QComboBox()
        self.model_combo = QComboBox()
        for combo in (self.deck_combo, self.model_combo):
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            # Long deck names must not dictate the window width.
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(20)
        self.deck_combo.currentTextChanged.connect(self._refresh_btn)
        self.model_combo.currentTextChanged.connect(self._on_model_changed)
        af.addRow("Deck:", self.deck_combo)
        af.addRow("Note type:", self.model_combo)
        vbox.addWidget(anki_box)

        self.map_box = QGroupBox("Field Mapping")
        map_layout = QVBoxLayout(self.map_box)
        map_layout.setContentsMargins(12, 10, 12, 10)
        # Note types can have many fields: scroll rather than squeeze the rows.
        self._map_scroll = FitScrollArea(min_height=60)   # always ≥ 2 rows
        self._map_scroll.setWidgetResizable(True)
        self._map_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._map_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._map_scroll.setStyleSheet(
            "#qt_scrollarea_viewport, #mapContent { background: transparent; }")
        map_content = QWidget()
        map_content.setObjectName("mapContent")
        self.map_form = QFormLayout(map_content)
        self.map_form.setSpacing(8)
        self.map_form.setContentsMargins(0, 0, 0, 0)
        self._map_scroll.setWidget(map_content)
        map_layout.addWidget(self._map_scroll)
        vbox.addWidget(self.map_box)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #3c3c3c;")
        vbox.addWidget(sep)

        bot = QHBoxLayout()
        bot.setContentsMargins(0, 4, 0, 0)
        self.status_lbl = QLabel()
        self.status_lbl.setStyleSheet("color: #858585; font-size: 12px;")
        self.insert_btn = QPushButton("Insert")
        self.insert_btn.setMinimumHeight(36)
        self.insert_btn.setFixedWidth(100)
        self.insert_btn.setEnabled(False)
        self.insert_btn.setToolTip("Type a card yourself: a form with an input for each @variable in Field Mapping")
        self.insert_btn.clicked.connect(self._open_insert)
        self.preview_btn = QPushButton("Preview")
        self.preview_btn.setMinimumHeight(36)
        self.preview_btn.setFixedWidth(100)
        self.preview_btn.setEnabled(False)
        primary(self.preview_btn)
        self.preview_btn.clicked.connect(self._open_preview)
        bot.addWidget(self.status_lbl, 1)
        bot.addWidget(self.insert_btn)
        bot.addSpacing(6)
        bot.addWidget(self.preview_btn)
        vbox.addLayout(bot)

    def _size_to_screen(self):
        """Qt opens a window at most 2/3 of the screen tall: too short for the
        results plus a note type with many fields."""
        avail = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        self.resize(min(max(self.sizeHint().width(), 760), int(avail.width() * 0.9)),
                    max(self.minimumSizeHint().height(), min(int(avail.height() * 0.85), 960)))

    # ── Results filter (Ctrl+F) ───────────────────────────────────────────

    def eventFilter(self, obj, event):
        # The viewport resizes with the window and when the scrollbar appears
        if obj is self.results_list.viewport() and event.type() == QEvent.Type.Resize:
            self._place_filter()
        # Replaces QListWidget's own Ctrl+C, which copies the raw display text
        # of the current row only
        elif (obj is self.results_list and event.type() == QEvent.Type.KeyPress
              and event.matches(QKeySequence.StandardKey.Copy)):
            self._copy_rows(self._checked_items() or [self.results_list.currentItem()])
            return True
        return super().eventFilter(obj, event)

    def _place_filter(self):
        vp = self.results_list.viewport().geometry()
        self._filter_edit.move(vp.right() - self._filter_edit.width() - 5, vp.top() + 5)

    def _show_filter(self):
        self._place_filter()
        self._filter_edit.show()
        self._filter_edit.raise_()
        self._filter_edit.setFocus()
        self._filter_edit.selectAll()

    def _hide_filter_for_new_results(self):
        # Keep keyboard focus in the search box while typing a new word
        self._filter_edit.blockSignals(True)
        self._filter_edit.clear()
        self._filter_edit.blockSignals(False)
        self._filter_edit.hide()

    def _hide_filter(self):
        self._filter_edit.clear()   # restores the original order
        self._filter_edit.hide()
        self.results_list.setFocus()

    def _apply_filter(self):
        """Within each section, move fuzzy matches to the top (best first) and dim
        the rest. Items are moved, not rebuilt, so check states survive."""
        query = self._filter_edit.text()
        lst   = self.results_list
        items = [lst.takeItem(0) for _ in range(lst.count())]

        def score(item):
            d = item.data(Qt.ItemDataRole.UserRole)
            return _fuzzy_score(query, f"{d['german']} {d['english']}") if query.strip() else None

        ordered, section = [], []
        def flush():
            scored = [(score(it), it) for it in section]
            scored.sort(key=lambda p: (p[0] is None, -(p[0] or 0), p[1].data(_ORDER_ROLE)))
            for sc, it in scored:
                dim = bool(query.strip()) and sc is None
                it.setData(Qt.ItemDataRole.ForegroundRole,
                           QBrush(QColor("#5a5a5a")) if dim else it.data(_COLOR_ROLE))
                ordered.append(it)
            section.clear()

        for it in items:
            if it.data(Qt.ItemDataRole.UserRole) is None:   # section header stays put
                flush()
                ordered.append(it)
            else:
                section.append(it)
        flush()

        lst.blockSignals(True)
        for it in ordered:
            lst.addItem(it)
        lst.blockSignals(False)
        self._open_row_labels()   # moving rows closed them
        lst.scrollToTop()

    def _open_row_labels(self):
        """Selectable text for every meaning row."""
        lst = self.results_list
        for i in range(lst.count()):
            item = lst.item(i)
            if item.data(Qt.ItemDataRole.UserRole):
                lst.openPersistentEditor(item)

    # ── Copy (right-click / Ctrl+C) ───────────────────────────────────────

    def _on_results_context_menu(self, pos):
        checked = self._checked_items()
        item    = self.results_list.itemAt(pos)
        menu    = QMenu(self)
        label   = self.results_list.itemWidget(item) if item is not None else None
        if isinstance(label, _SelectableMeaning) and label.hasSelectedText():
            selection = label.selected_plain_text()
            menu.addAction("Copy").triggered.connect(lambda: QApplication.clipboard().setText(selection))
            menu.addSeparator()
        copy_checked = menu.addAction(f"Copy checked ({len(checked)})" if checked else "Copy checked")
        copy_checked.setEnabled(bool(checked))
        copy_checked.triggered.connect(lambda: self._copy_rows(checked))
        if item is not None and item.data(Qt.ItemDataRole.UserRole):   # not a section header
            menu.addAction("Copy this row").triggered.connect(lambda: self._copy_rows([item]))
        # QAbstractScrollArea reports the position in viewport coordinates
        menu.exec(self.results_list.viewport().mapToGlobal(pos))

    def _copy_rows(self, items: list):
        """Whole meaning blocks, in the list's current order."""
        lines = [_row_copy_text(it.data(Qt.ItemDataRole.UserRole))
                 for it in items if it is not None and it.data(Qt.ItemDataRole.UserRole)]
        if not lines:
            return
        QApplication.clipboard().setText("\n".join(lines))
        self._set_status(f"Copied {len(lines)} row{'s' if len(lines) != 1 else ''}")

    # ── Anki ──────────────────────────────────────────────────────────────

    _ANKI_LOADING = "Loading decks and note types from Anki…"

    def _populate_anki(self):
        self._set_status(self._ANKI_LOADING)
        self._anki_loader = AnkiLoader()
        self._anki_loader.loaded.connect(self._on_anki_loaded)
        self._anki_loader.failed.connect(
            lambda _: self._set_status("⚠  Anki not connected — open Anki and restart"))
        self._anki_loader.start()

    def _on_anki_loaded(self, decks: list, models: list):
        if self.status_lbl.text() == self._ANKI_LOADING:   # keep search status
            self._set_status("")
        for combo, names, saved in ((self.deck_combo, decks, self.config.get("deck", "")),
                                    (self.model_combo, models, self.config.get("model", ""))):
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(names)
            if saved in names:
                combo.setCurrentText(saved)
            combo.blockSignals(False)
        self._on_model_changed(self.model_combo.currentText())

    def _on_model_changed(self, model: str):
        while self.map_form.rowCount():
            self.map_form.removeRow(0)
        self.field_edits.clear()
        self._field_labels.clear()
        self._samples.clear()
        fields, self._shown_fields, self._card_templates = [], None, {}
        if model:
            try:
                fields = anki("modelFieldNames", modelName=model)
            except Exception as exc:
                self._set_status(f"⚠  Couldn't load the fields of '{model}': {exc}")
            if fields:
                try:   # to warn about fields no card displays, and the preview's field order
                    self._card_templates = anki("modelTemplates", modelName=model)
                    self._shown_fields = shown_fields(self._card_templates)
                except Exception:
                    pass
        saved = self.config.get("templates", {}).get(model)
        if saved is None:   # settings from before templates: one fixed option per field
            saved = {field: LEGACY_OPTIONS.get(option, "")
                     for field, option in self.config.get("mappings", {}).get(model, {}).items()}
        for field in fields:
            edit = TemplateEdit(TOKEN_HELP)
            edit.setText(saved.get(field, ""))
            edit.setPlaceholderText("Skip · type @ to choose")
            field_label = QLabel(field + ":")
            field_label.setTextFormat(Qt.TextFormat.PlainText)
            self.map_form.addRow(field_label, edit)   # its sample shows on hover
            self.field_edits[field] = edit
            self._field_labels[field] = field_label
            edit.textChanged.connect(self._refresh_btn)
        self._refresh_btn()

    def _not_shown(self, field: str) -> bool:
        """No card template of the note type displays this field."""
        return self._shown_fields is not None and field.casefold() not in self._shown_fields

    def _update_samples(self):
        checked = self._checked_items()
        results = self._search_data.get("results", [])
        meanings = [item.data(Qt.ItemDataRole.UserRole) for item in checked]
        if not meanings and results:
            meanings = [card_pair(results[0])]
        card = combine_meanings(meanings) if meanings else None
        for field, edit in self.field_edits.items():
            template = edit.text()
            if not template.strip():
                lines = ["Skipped: this field stays empty"]
            elif card:
                sounds = {request: "…" for request in field_audio(template, card)}
                lines = _sample_lines(render_field(template, card, "[picture]", sounds)) or ["(empty)"]
            else:
                lines = ["Search a word to see this field's content"]
            warning = (f"⚠ No card of this note type shows {field}, so Anki won't display it."
                       " Use a field the cards show." if self._not_shown(field) else "")
            self._samples[field] = " · ".join(([warning] if warning else []) + lines)
            tip = "<br>".join(escape(line) for line in lines)
            if warning:
                tip = f'<p style="color:{_WARNING_COLOR}">{escape(warning)}</p>' + tip
            edit.setToolTip(f"{tip}<hr><small>{_TEMPLATE_HINT}</small>")
            label = self._field_labels[field]
            label.setStyleSheet(f"color:{_WARNING_COLOR};" if warning else "")
            label.setToolTip(warning)

    # ── Live search ───────────────────────────────────────────────────────

    def _on_text_changed(self, text: str):
        if len(text.strip()) >= 2:
            self._debounce.start()
        else:
            self._debounce.stop()
            self._stop_workers()
            self._hide_filter_for_new_results()
            self.results_list.clear()
            self._word_label.setText("German-English dictionary")
            self._search_data = {}
            self._set_status("")
            self._refresh_btn()

    def _stop_workers(self):
        if self._worker and self._worker.isRunning():
            self._worker.quit()
            self._worker.wait(300)

    def _do_search(self):
        word = self.search_edit.text().strip()
        if not word:
            return
        self._stop_workers()
        self._hide_filter_for_new_results()
        self.results_list.clear()
        self._word_label.setText("German-English dictionary")
        self._search_data = {}
        self._refresh_btn()
        self._set_status(f"Searching '{word}'…")

        self._worker = SearchWorker(word)
        self._worker.finished.connect(self._on_results)
        self._worker.error.connect(self._on_err)
        self._worker.start()

    def _on_results(self, data: dict):
        self._search_data = data
        results = data.get("results", [])
        self._word_label.setText(card_pair(results[0])["german"] if results else "German-English dictionary")

        if not results:
            self._set_status("No results found.")
            return

        self.results_list.blockSignals(True)
        self.results_list.clear()
        self.results_list.addItem(_make_section_header("German-English dictionary"))
        for r in results:
            pair = card_pair(r)
            german = pair["german"]
            content = r["content"]
            item = QListWidgetItem(content)
            item.setData(Qt.ItemDataRole.UserRole, pair)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setToolTip(f"{german}\n{content}")
            self.results_list.addItem(item)

        for i in range(self.results_list.count()):
            item = self.results_list.item(i)
            item.setData(_ORDER_ROLE, i)
            item.setData(_COLOR_ROLE, item.data(Qt.ItemDataRole.ForegroundRole))
        self.results_list.blockSignals(False)
        self._open_row_labels()
        if self._filter_edit.text().strip():   # filter typed while the search ran
            self._apply_filter()
        self._refresh_btn()

        n         = len(results)
        img_count = len(data.get("images", []))
        extras    = [f"{img_count} image{'s' if img_count > 1 else ''}"] if img_count else []
        suffix    = f"  ·  {', '.join(extras)}" if extras else ""
        warning = f" · {data['warning']}" if data.get("warning") else ""
        self._set_status(f"{n} result{'s' if n != 1 else ''}{suffix}{warning}")

    def _on_err(self, msg: str):
        self._set_status(f"Error: {msg}")

    # ── Preview ───────────────────────────────────────────────────────────

    def _checked_items(self) -> list[QListWidgetItem]:
        """Checked rows (never section headers), in the list's current order."""
        lst = self.results_list
        return [it for it in (lst.item(i) for i in range(lst.count()))
                if it.data(Qt.ItemDataRole.UserRole) and it.checkState() == Qt.CheckState.Checked]

    def _preview_setup(self) -> tuple[str, str, dict[str, str]] | None:
        """Deck, note type and templates for a preview, saved; None (and a hint)
        when every template is empty: the popup would be empty."""
        deck      = self.deck_combo.currentText()
        model     = self.model_combo.currentText()
        templates = {f: e.text().strip() for f, e in self.field_edits.items()}
        if not any(templates.values()):
            self._set_status("Type @ in a Field Mapping box to choose what an Anki field gets")
            return None
        self.config["deck"]  = deck
        self.config["model"] = model
        self.config.setdefault("templates", {})[model] = templates
        save_config(self.config)
        return deck, model, templates

    def _show_preview(self, card: dict, images: list[dict], deck: str, model: str,
                      templates: dict[str, str], parent=None) -> bool:
        """Preview & Add for `card`; true once the note was added."""
        dlg = PreviewDialog(
            card          = card,
            images        = images,
            deck          = deck,
            model         = model,
            templates     = templates,
            hidden_fields = {f for f, t in templates.items() if t and self._not_shown(f)},
            card_templates = self._card_templates,
            config        = self.config,   # Settings saves the chosen voices in it
            parent        = parent or self,
        )
        return dlg.exec() == QDialog.DialogCode.Accepted

    def _open_insert(self):
        """A card typed by hand: the Insert form, then Preview & Add."""
        setup = self._preview_setup()
        if setup is None:
            return
        deck, model, templates = setup
        form = InsertDialog(
            templates,
            lambda card, parent: self._show_preview(card, [], deck, model, templates, parent),
            parent=self)
        if form.exec() == QDialog.DialogCode.Accepted:
            self._set_status(f"✓  Added your card to '{deck}'")

    def _open_preview(self):
        selected = [item.data(Qt.ItemDataRole.UserRole) for item in self._checked_items()]
        if not selected:
            return
        setup = self._preview_setup()
        if setup is None:
            return
        deck, model, templates = setup
        if self._show_preview(combine_meanings(selected), self._search_data.get("images", []),
                              deck, model, templates):
            self._set_status(f"✓  Added card with {len(selected)} meaning(s) to '{deck}'")
            self.results_list.blockSignals(True)
            for i in range(self.results_list.count()):
                item = self.results_list.item(i)
                if item.data(Qt.ItemDataRole.UserRole):  # skip section headers
                    item.setCheckState(Qt.CheckState.Unchecked)
            self.results_list.blockSignals(False)
            self._refresh_btn()

    def _refresh_btn(self):
        self.preview_btn.setEnabled(bool(self._checked_items()) and bool(self.deck_combo.currentText()))
        self.insert_btn.setEnabled(bool(self.deck_combo.currentText()))
        self._update_samples()

    def _set_status(self, msg: str):
        self.status_lbl.setText(msg)

    def closeEvent(self, event):
        self._stop_workers()
        if self._anki_loader is not None:
            self._anki_loader.wait()
        super().closeEvent(event)


# ── App icon ─────────────────────────────────────────────────────────────────

def _render_icon_pixmap(size: int = 256) -> QPixmap:
    px = QPixmap(size, size)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    # Dark rounded background
    p.setBrush(QBrush(QColor("#1e1e1e")))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(0, 0, size, size, size // 5, size // 5)
    # ♾ symbol
    p.setPen(QColor("#d4d4d4"))
    f = QFont()
    f.setPixelSize(int(size * 0.72))
    p.setFont(f)
    p.drawText(px.rect(), Qt.AlignmentFlag.AlignCenter, "♾")
    p.end()
    return px


def _save_icon_ico(path: str, sizes=(16, 20, 24, 32, 40, 48, 64, 128, 256)):
    """Write the app icon as a multi-resolution .ico (PNG-compressed entries).
    Must run on the native platform plugin — under 'offscreen' there are no
    fonts and ♾ renders as an empty box."""
    base = _render_icon_pixmap(256)
    blobs = []
    for s in sizes:
        px = base if s == 256 else base.scaled(
            s, s, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        px.save(buf, "PNG")
        blobs.append((s, bytes(buf.data())))
    out = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    for s, data in blobs:
        out += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    with open(path, "wb") as fh:
        fh.write(out + b"".join(d for _, d in blobs))


def _install_app_icon(px: QPixmap):
    """Save icon PNG into XDG hicolor tree so .desktop entries can reference it."""
    icon_dir = pathlib.Path.home() / ".local/share/icons/hicolor/256x256/apps"
    icon_dir.mkdir(parents=True, exist_ok=True)
    px.save(str(icon_dir / "dict-anki.png"), "PNG")


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    app = QApplication(sys.argv)
    app.setApplicationName("dict-anki")
    app.setApplicationDisplayName("Glosbe → Anki")
    app.setStyle("Fusion")
    app.setStyleSheet(APP_STYLE)

    icon_px = _render_icon_pixmap(256)
    app_icon = QIcon(icon_px)
    app.setWindowIcon(app_icon)
    _install_app_icon(icon_px)

    win = MainWindow()
    win.setWindowIcon(app_icon)
    win.show()
    win.search_edit.setFocus()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
