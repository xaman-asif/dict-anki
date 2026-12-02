#!/usr/bin/env python3
"""Glosbe → Anki main window and desktop entry point."""
import difflib
import pathlib
import re
import struct
import sys
import unicodedata

from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QDialog, QWidget, QVBoxLayout, QHBoxLayout,
    QFormLayout, QLabel, QLineEdit, QPushButton, QListWidget, QListWidgetItem,
    QComboBox, QGroupBox, QSizePolicy, QFrame, QMenu, QStyledItemDelegate, QStyle,
)
from PyQt6.QtCore import Qt, QThread, pyqtSignal, QTimer, QSize, QBuffer, QIODevice, QEvent
from PyQt6.QtGui import (
    QPixmap, QIcon, QPainter, QFont, QBrush, QColor, QShortcut, QKeySequence, QTextDocument,
)

from cards import FIELD_HELP, FIELD_OPTIONS, card_pair, combine_meanings
from glosbe import fetch_search
from integrations import anki, load_config, save_config
from preview import PreviewDialog
from widgets import ContentLabel, CopyableComboBox, plain_html, primary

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
    QLineEdit {
        border: 1px solid #3c3c3c;
        border-radius: 4px;
        padding: 4px 8px;
        background-color: #3c3c3c;
        color: #d4d4d4;
        font-size: 14px;
    }
    QLineEdit:focus { border-color: #0078d4; }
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


def _make_section_header(title: str) -> QListWidgetItem:
    item = QListWidgetItem(f"  {title}")
    item.setFlags(Qt.ItemFlag.NoItemFlags)
    item.setForeground(QBrush(QColor("#9cdcfe")))
    item.setBackground(QBrush(QColor("#1a1a1a")))
    f = item.font()
    f.setBold(True)
    item.setFont(f)
    return item


class _MeaningDelegate(QStyledItemDelegate):
    """Render rich meaning blocks while keeping QListWidget's native checkboxes."""
    def _document(self, option, index):
        document = QTextDocument()
        document.setDefaultFont(option.font)
        brush = index.data(Qt.ItemDataRole.ForegroundRole)
        color = brush.color().name() if brush else "#d4d4d4"
        document.setHtml(f'<div style="color:{color}">{index.data(Qt.ItemDataRole.UserRole)["search_html"]}</div>')
        document.setTextWidth(max(100, option.rect.width() - 36))
        return document

    def paint(self, painter, option, index):
        if not index.data(Qt.ItemDataRole.UserRole):
            return super().paint(painter, option, index)
        self.initStyleOption(option, index)
        document = self._document(option, index)
        option.text = ""
        style = option.widget.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)
        rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, option.widget)
        painter.save()
        painter.translate(rect.topLeft())
        document.drawContents(painter)
        painter.restore()

    def sizeHint(self, option, index):
        if not index.data(Qt.ItemDataRole.UserRole):
            return super().sizeHint(option, index)
        self.initStyleOption(option, index)
        size = self._document(option, index).size().toSize()
        return QSize(size.width() + 36, size.height() + 12)


def _row_copy_text(stored: dict) -> str:
    """Clipboard text includes the complete selected meaning block."""
    return f"{stored['german']} → {stored['english']}"


# ── Main Window ───────────────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.config        = load_config()
        self._search_data: dict = {}
        self._worker: SearchWorker | None = None
        self.field_combos: dict[str, QComboBox] = {}
        self._mapping_examples: dict[str, QLabel] = {}

        self._debounce = QTimer()
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(600)
        self._debounce.timeout.connect(self._do_search)

        self._build_ui()
        self._populate_anki()

        QShortcut(QKeySequence.StandardKey.Find, self, activated=self._show_filter)

    # ── UI ────────────────────────────────────────────────────────────────

    def _build_ui(self):
        self.setWindowTitle("Glosbe → Anki")
        self.setMinimumSize(580, 660)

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

        self.results_list = QListWidget()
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

        self.deck_combo = CopyableComboBox()
        self.deck_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.deck_combo.currentTextChanged.connect(self._refresh_btn)
        af.addRow("Deck:", self.deck_combo)

        self.model_combo = CopyableComboBox()
        self.model_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.model_combo.currentTextChanged.connect(self._on_model_changed)
        af.addRow("Note type:", self.model_combo)
        vbox.addWidget(anki_box)

        self.map_box  = QGroupBox("Field Mapping")
        self.map_form = QFormLayout(self.map_box)
        self.map_form.setSpacing(8)
        self.map_form.setContentsMargins(12, 10, 12, 10)
        vbox.addWidget(self.map_box)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #3c3c3c;")
        vbox.addWidget(sep)

        bot = QHBoxLayout()
        bot.setContentsMargins(0, 4, 0, 0)
        self.status_lbl = QLabel()
        self.status_lbl.setStyleSheet("color: #858585; font-size: 12px;")
        self.preview_btn = QPushButton("Preview")
        self.preview_btn.setMinimumHeight(36)
        self.preview_btn.setFixedWidth(100)
        self.preview_btn.setEnabled(False)
        primary(self.preview_btn)
        self.preview_btn.clicked.connect(self._open_preview)
        bot.addWidget(self.status_lbl, 1)
        bot.addWidget(self.preview_btn)
        vbox.addLayout(bot)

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
        lst.scrollToTop()

    # ── Copy (right-click / Ctrl+C) ───────────────────────────────────────

    def _on_results_context_menu(self, pos):
        checked = self._checked_items()
        item    = self.results_list.itemAt(pos)
        menu    = QMenu(self)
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

    def _populate_anki(self):
        try:
            decks  = sorted(anki("deckNames"))
            models = sorted(anki("modelNames"))
        except Exception:
            self._set_status("⚠  Anki not connected — open Anki and restart")
            return

        saved_deck  = self.config.get("deck",  "")
        saved_model = self.config.get("model", "")

        self.deck_combo.blockSignals(True)
        self.deck_combo.addItems(decks)
        if saved_deck in decks:
            self.deck_combo.setCurrentText(saved_deck)
        self.deck_combo.blockSignals(False)

        self.model_combo.blockSignals(True)
        self.model_combo.addItems(models)
        if saved_model in models:
            self.model_combo.setCurrentText(saved_model)
        self.model_combo.blockSignals(False)

        self._on_model_changed(self.model_combo.currentText())

    def _on_model_changed(self, model: str):
        while self.map_form.rowCount():
            self.map_form.removeRow(0)
        self.field_combos.clear()
        self._mapping_examples.clear()
        if not model:
            return
        try:
            fields = anki("modelFieldNames", modelName=model)
        except Exception:
            return
        saved = self.config.get("mappings", {}).get(model, {})
        for field in fields:
            combo = QComboBox()
            combo.addItems(FIELD_OPTIONS)
            for i, option in enumerate(FIELD_OPTIONS):
                combo.setItemData(i, FIELD_HELP[option], Qt.ItemDataRole.ToolTipRole)
            combo.setCurrentText(saved.get(field, "Skip"))
            row = QWidget()
            layout = QVBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(3)
            layout.addWidget(combo)
            example = ContentLabel()
            example.setTextFormat(Qt.TextFormat.PlainText)
            example.setWordWrap(True)
            example.setStyleSheet("font-size:11px;color:#aaa;")
            layout.addWidget(example)
            field_label = ContentLabel(field + ":")
            field_label.setTextFormat(Qt.TextFormat.PlainText)
            self.map_form.addRow(field_label, row)
            self.field_combos[field] = combo
            self._mapping_examples[field] = example
            combo.currentTextChanged.connect(self._update_mapping_examples)
        self._update_mapping_examples()

    def _update_mapping_examples(self):
        checked = self._checked_items()
        results = self._search_data.get("results", [])
        meanings = [item.data(Qt.ItemDataRole.UserRole) for item in checked]
        if not meanings and results:
            meanings = [card_pair(results[0])]
        card = combine_meanings(meanings) if meanings else None
        for field, combo in self.field_combos.items():
            mapping = combo.currentText()
            example = FIELD_HELP[mapping]
            if card and mapping == "German word":
                example = plain_html(card["german_html"]).replace("\n", " · ") + " [sound:…]"
            elif card and mapping == "English translation":
                example = plain_html(card["english_html"]).replace("\n", " · ")
            self._mapping_examples[field].setText(f"{field} ← {example}")
            combo.setToolTip(FIELD_HELP[mapping])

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

    def _open_preview(self):
        selected = [item.data(Qt.ItemDataRole.UserRole) for item in self._checked_items()]
        if not selected:
            return

        deck    = self.deck_combo.currentText()
        model   = self.model_combo.currentText()
        mapping = {f: c.currentText() for f, c in self.field_combos.items()}

        self.config["deck"]  = deck
        self.config["model"] = model
        self.config.setdefault("mappings", {})[model] = mapping
        save_config(self.config)

        dlg = PreviewDialog(
            card         = combine_meanings(selected),
            images       = self._search_data.get("images", []),
            audio_text   = selected[0]["audio_text"],
            deck         = deck,
            model        = model,
            field_mapping= mapping,
            parent       = self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted:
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
        self._update_mapping_examples()

    def _set_status(self, msg: str):
        self.status_lbl.setText(msg)

    def closeEvent(self, event):
        self._stop_workers()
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
