"""Shared Qt widgets and HTML-to-text helpers."""
import math
import re
from html import escape

from bs4 import BeautifulSoup
from PyQt6.QtCore import QMimeData, QPointF, Qt, QSize, QEvent, pyqtSignal
from PyQt6.QtGui import (
    QClipboard, QDesktopServices, QFont, QFontMetrics, QKeySequence, QStandardItem, QStandardItemModel, QTextCursor,
    QTextDocument,
)
from PyQt6.QtWidgets import (
    QApplication, QCompleter, QLabel, QMenu, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QTextBrowser,
)

from rich_text import clipboard_mime, emphasis_mime


def primary(btn: QPushButton) -> QPushButton:
    btn.setProperty("class", "primary")
    btn.style().unpolish(btn)
    btn.style().polish(btn)
    return btn


def plain_selection(text: str) -> str:
    """QLabel.selectedText() marks paragraphs, frames and table cells with
    special characters; copy them as line breaks."""
    for mark in ("\u2029", "\u2028", "\ufdd0", "\ufdd1"):
        text = text.replace(mark, "\n")
    return re.sub(r"\n{2,}", "\n", text.replace("\xa0", " ")).strip("\n")


class CopyLabel(QLabel):
    """Copies its selection with its emphasis (bold, italic…) only. QLabel's own
    copy adds HTML with a <p>, which pastes into Anki as a line of its own, and
    the theme's colours."""
    def _document(self) -> QTextDocument:
        """QLabel gives no access to its own; this equal one has the same positions and layout."""
        document = QTextDocument()
        document.setDocumentMargin(0)
        document.setDefaultFont(self.font())
        document.setHtml(self.text())
        return document

    def select_line_at(self, point: QPointF):
        """Select the paragraph or table cell at `point`, however many lines it wraps to."""
        margin = self.margin()
        area = self.contentsRect().adjusted(margin, margin, -margin, -margin)
        document = self._document()
        document.setTextWidth(area.width())
        position = document.documentLayout().hitTest(point - QPointF(area.topLeft()), Qt.HitTestAccuracy.FuzzyHit)
        block = document.findBlock(position)
        if block.length() > 1:
            self.setSelection(block.position(), block.length() - 1)

    def selected_mime(self) -> QMimeData:
        text = self.selectedText()
        if not Qt.mightBeRichText(self.text()):
            mime = QMimeData()
            mime.setText(plain_selection(text))
            return mime
        document = self._document()
        cursor = QTextCursor(document)
        cursor.setPosition(self.selectionStart())
        cursor.setPosition(self.selectionStart() + len(text.encode("utf-16-le")) // 2,   # Qt counts UTF-16 units
                           QTextCursor.MoveMode.KeepAnchor)
        selected = QTextDocument()
        QTextCursor(selected).insertFragment(cursor.selection())
        return emphasis_mime(selected)

    def _copy(self):
        QApplication.clipboard().setMimeData(self.selected_mime())

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            if self.hasSelectedText():
                self._copy()
            event.setAccepted(self.hasSelectedText())   # none: the parent's copy, if any
            return
        super().keyPressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        clipboard = QApplication.clipboard()
        if self.hasSelectedText() and clipboard.supportsSelection():   # Linux: middle-click paste
            clipboard.setMimeData(self.selected_mime(), QClipboard.Mode.Selection)


class ContentLabel(CopyLabel):
    """Selectable text; only for the headword below the search bar."""
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                     | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        copy = menu.addAction("Copy")
        copy.setEnabled(self.hasSelectedText())
        copy.triggered.connect(self._copy)
        menu.addAction("Select All").triggered.connect(lambda: self.setSelection(0, len(self.text())))
        menu.exec(event.globalPos())
        menu.deleteLater()


class AutoFitLabel(QLabel):
    """Shrink title text to fit, then wrap at the minimum font size."""
    def __init__(self, text: str, max_px: int = 15, min_px: int = 9, parent=None):
        super().__init__(text, parent)
        self._max_px = max_px
        self._min_px = min_px
        font = self.font()
        font.setBold(True)
        font.setPixelSize(max_px)
        self.setFont(font)
        self.setToolTip(text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        avail = self.contentsRect().width()
        if avail <= 0:
            return
        font = QFont(self.font())
        px = self._max_px
        while px > self._min_px:
            font.setPixelSize(px)
            if QFontMetrics(font).horizontalAdvance(self.text()) <= avail:
                break
            px -= 1
        font.setPixelSize(px)
        self.setFont(font)
        self.setWordWrap(QFontMetrics(font).horizontalAdvance(self.text()) > avail)


class FitScrollArea(QScrollArea):
    """Prefers its content's full height and keeps at least `min_height` of it;
    scrolls instead of squeezing the content."""
    def __init__(self, min_height: int = 0, parent=None):
        super().__init__(parent)
        self._min_height = min_height

    def _content_height(self) -> int:
        widget = self.widget()
        return max(0, widget.sizeHint().height()) + 2 * self.frameWidth() if widget is not None else 0

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        hint.setHeight(self._content_height())
        return hint

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        hint.setHeight(min(self._content_height(), self._min_height))
        return hint

    def eventFilter(self, obj, event):
        # Rows added to a visible window appear later: re-offer the new height.
        if obj is self.widget() and event.type() == QEvent.Type.LayoutRequest:
            self.updateGeometry()
        return super().eventFilter(obj, event)


class TemplateEdit(QPlainTextEdit):
    """An Anki field's content as @tokens and what is typed between them (commas,
    spaces, Enter for a new line), shown as typed. Typing @ lists every token;
    letters after it filter the list, and Enter, Tab or a click inserts one.
    Grows with its lines; Tab moves on, as in a line edit."""
    def __init__(self, tokens: dict[str, str], parent=None):
        super().__init__(parent)
        self.setTabChangesFocus(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(1)
        self._names = {name.casefold() for name in tokens}
        model = QStandardItemModel(self)
        for name, help_text in tokens.items():
            item = QStandardItem("@" + name)
            item.setToolTip(help_text)
            item.setEditable(False)
            model.appendRow(item)
        self._completer = QCompleter(model, self)
        self._completer.setWidget(self)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)   # "@sent" finds both sentences
        self._completer.activated[str].connect(self._insert)
        # The popup paints rows with a QItemDelegate: palette colours, not ::item rules.
        self._completer.popup().setStyleSheet(
            "QListView { background-color: #252526; color: #d4d4d4; border: 1px solid #3c3c3c;"
            " selection-background-color: #094771; selection-color: #ffffff; }")
        self.textChanged.connect(self._fit_height)

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, text: str):
        self.setPlainText(text)

    def token_popup(self):
        return self._completer.popup()

    def _fit_height(self):
        # Every line shows (wrapped ones too); only the height changes, so no loop.
        lines, block = 0, self.document().begin()
        while block.isValid():
            lines += max(1, block.layout().lineCount())
            block = block.next()
        chrome = self.height() - self.viewport().height()
        self.setFixedHeight(math.ceil(lines * self.fontMetrics().lineSpacing()
                                      + 2 * self.document().documentMargin()) + chrome)

    def minimumSizeHint(self) -> QSize:
        # The fitted height, not a scroll area's generic minimum.
        return QSize(super().minimumSizeHint().width(), self.minimumHeight())

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_height()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._fit_height()

    def event(self, event):
        # With the list open, Tab inserts the highlighted token instead of moving
        # focus (the completer acts on keys this widget ignores).
        if (event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
                and self._completer.popup().isVisible()):
            event.ignore()
            return False
        return super().event(event)

    def keyPressEvent(self, event):
        if self._completer.popup().isVisible() and event.key() in (
                Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape, Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            event.ignore()   # the completer inserts the token or closes the list
            return
        super().keyPressEvent(event)
        if event.text():   # typing or deleting, not moving the cursor
            self._show_tokens()

    def _token_start(self) -> int:
        return self.text().rfind("@", 0, self.textCursor().position())

    def _show_tokens(self):
        start = self._token_start()
        popup = self._completer.popup()
        typed = self.text()[start + 1:self.textCursor().position()] if start >= 0 else ""
        if start < 0 or "\n" in typed or " ".join(typed.split()).casefold() in self._names:
            popup.hide()
            return
        self._completer.setCompletionPrefix(typed)
        if not self._completer.completionCount():
            popup.hide()
            return
        rect = self.cursorRect().translated(self.viewport().pos())
        rect.setWidth(popup.sizeHintForColumn(0) + popup.verticalScrollBar().sizeHint().width() + 8)
        self._completer.complete(rect)
        popup.setCurrentIndex(self._completer.completionModel().index(0, 0))   # Enter takes the first

    def _insert(self, token: str):
        start = self._token_start()
        if start < 0:
            return
        cursor = self.textCursor()
        end = cursor.position()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(token + " ")   # one undo step
        self.setTextCursor(cursor)


def plain_html(html: str) -> str:
    document = QTextDocument()
    document.setHtml(html)
    return document.toPlainText()


_SOUND_RE = re.compile(r"\[sound:([^\]]+)\]")
_VIEW_FORMAT = "application/x-dict-anki-field"   # a preview selection with its links and markers
_ZWSP = chr(0x200B)   # keeps a marker anchor alive through Qt rich-text edits
FIELD_WRAPPER = '<div style="text-align:center;color:black">'
_MAX_PICTURE_WIDTH = 440   # a wider picture shows this wide in the preview only; the field keeps it


class FieldView(QTextBrowser):
    """One field's HTML, editable in place, in Anki's card font (Arial 20 px) on
    black: text the field makes black shows white here, while the field HTML
    keeps black and gets no background. Qt has no <details>: each becomes a ▸/▾ link that
    opens and closes it, and its hidden content survives edits. [sound:…] shows
    as a 🔊 link that plays the clip; pictures come only from `images`, never
    from files or the network. edited() carries the field HTML after an edit."""
    edited = pyqtSignal(str)
    sound_clicked = pyqtSignal(str)

    def __init__(self, images: dict, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setReadOnly(False)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction
                                     | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        # Black preview (user's choice): display only, the field HTML gets no background.
        self.setStyleSheet("QTextBrowser { background-color: black; color: white;"
                           " border: 1px solid transparent; border-radius: 3px; }"
                           " QTextBrowser:focus { border-color: #0078d4; }")
        self.setPlaceholderText("(empty)")
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        font = QFont("Arial")
        font.setPixelSize(20)   # Anki's default card style
        self.document().setDefaultFont(font)
        self._images = images
        self._html = ""
        self._expanded: set[int] = set()
        self._loading = False
        self._history: list[str] = [""]
        self._history_index = 0
        self.anchorClicked.connect(self._on_link)
        self.textChanged.connect(self._handle_text_changed)
        self.document().documentLayout().documentSizeChanged.connect(self._fit_height)
        self._fit_height()

    def html(self) -> str:
        return self._html

    def _fit_height(self, *_):
        # The whole field shows, no inner scrolling; only the height changes, so no loop.
        height = math.ceil(self.document().size().height()) + 2 * self.frameWidth() + 2
        self.setFixedHeight(max(40, height))
        self.updateGeometry()   # containers (e.g. a tab widget) follow the new hint

    # The fitted height, not a scroll area's generic 192 px: a tab widget sizes by hints.
    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), self.minimumHeight())

    def minimumSizeHint(self) -> QSize:
        return QSize(super().minimumSizeHint().width(), self.minimumHeight())

    def set_content(self, html: str, record: bool = False):
        """Show new field HTML; `record` keeps it undoable (else history restarts)."""
        if html == self._html:
            return
        self._html = html
        if record:
            if self._history_index > 0 and self._history[self._history_index - 1] == html:
                self._history_index -= 1
            elif self._history_index + 1 < len(self._history) and self._history[self._history_index + 1] == html:
                self._history_index += 1
            else:
                self._record_edit()
        else:
            self._history = [html]
            self._history_index = 0
        self._render()

    def image_arrived(self, name: str):
        """Lay out again so a picture that just loaded appears; text and cursor stay."""
        if name in self._html:
            self._loading = True
            try:
                self.document().markContentsDirty(0, self.document().characterCount())
            finally:
                self._loading = False

    def loadResource(self, kind, url):
        if kind == QTextDocument.ResourceType.ImageResource.value:
            image = self._images.get(url.toString())
            if image is not None and image.width() > _MAX_PICTURE_WIDTH:   # a pasted screenshot, say
                return image.scaledToWidth(_MAX_PICTURE_WIDTH, Qt.TransformationMode.SmoothTransformation)
            return image
        return None

    # setHtml() clears Qt's undo stack, so undo/redo walk field-HTML snapshots.
    def _record_edit(self):
        if self._history[self._history_index] == self._html:
            return
        del self._history[self._history_index + 1:]
        self._history.append(self._html)
        self._history_index += 1

    def _restore_edit(self, index: int):
        if not 0 <= index < len(self._history):
            return
        self._history_index = index
        self._html = self._history[index]
        self._render()
        self.edited.emit(self._html)

    def undo(self):
        self._restore_edit(self._history_index - 1)

    def redo(self):
        self._restore_edit(self._history_index + 1)

    def createMimeDataFromSelection(self) -> QMimeData:
        """The selected text without the view's markers (invisible characters,
        🔊); pasted into a preview field, everything as selected."""
        document = QTextDocument()
        QTextCursor(document).insertFragment(self.textCursor().selection())
        for mark in (_ZWSP, "🔊"):
            found = document.find(mark)
            while not found.isNull():
                if mark == _ZWSP or found.charFormat().anchorHref().startswith("sound:"):
                    found.removeSelectedText()
                found = document.find(mark, found)
        mime = clipboard_mime(document)
        mime.setData(_VIEW_FORMAT, super().createMimeDataFromSelection().html().encode())
        return mime

    def insertFromMimeData(self, source):
        if source.hasFormat(_VIEW_FORMAT):
            own = QMimeData()
            own.setHtml(bytes(source.data(_VIEW_FORMAT)).decode())
            source = own
        super().insertFromMimeData(source)

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu(event.pos())
        actions = menu.actions()
        if len(actions) >= 2:
            undo, redo = actions[:2]
            undo.triggered.disconnect()
            redo.triggered.disconnect()
            undo.setEnabled(self._history_index > 0)
            redo.setEnabled(self._history_index + 1 < len(self._history))
            undo.triggered.connect(self.undo)
            redo.triggered.connect(self.redo)
        menu.exec(event.globalPos())
        menu.deleteLater()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Undo):
            self.undo()
        elif event.matches(QKeySequence.StandardKey.Redo):
            self.redo()
        else:
            return super().keyPressEvent(event)
        event.accept()

    def _on_link(self, url):
        if url.scheme() == "section" and url.path().isdigit():
            self._expanded ^= {int(url.path())}   # presentation only, not an edit
            self._render()
        elif url.scheme() == "sound":
            self.sound_clicked.emit(url.path())
        elif url.scheme() == "https" and url.host() == "glosbe.com":
            QDesktopServices.openUrl(url)

    def _render(self):
        soup = BeautifulSoup(self._html, "html.parser")
        for index, details in enumerate(soup.find_all("details")):
            summary = details.find("summary", recursive=False)
            label = summary.get_text(" ", strip=True) if summary else "Details"
            if summary is not None:
                summary.decompose()
            is_open = index in self._expanded
            if not is_open:
                details.clear()
            link = soup.new_tag("a", href=f"section:{index}", style="color:#d4d4d4;text-decoration:none")
            link.string = ("▾ " if is_open else "▸ ") + label
            header = soup.new_tag("p", style="margin:0")
            header.append(link)
            details.insert(0, header)
            details.name = "div"
            # A named anchor at the end of the section's last block marks where it stops after edits.
            end = (details.find_all(["p", "td", "th", "li"]) or [header])[-1]
            end.append(soup.new_tag("a", attrs={"name": f"section-end:{index}"}))
            end.append(_ZWSP)
        html = _SOUND_RE.sub(lambda m: f'<a href="sound:{escape(m.group(1), quote=True)}" '
                                       'style="text-decoration:none">🔊</a>', str(soup))
        if html.startswith(FIELD_WRAPPER):
            # Shown in the view's own white; _edited_html() puts the black back.
            html = '<div style="text-align:center">' + html[len(FIELD_WRAPPER):]
        # Content changes and toggles only: setHtml during a resize once duplicated text.
        self._loading = True
        try:
            self.setHtml(html)
        finally:
            self._loading = False

    def _handle_text_changed(self):
        if self._loading:
            return
        self._html = self._edited_html()
        self._record_edit()
        self.edited.emit(self._html)

    def _edited_html(self) -> str:
        """Field HTML from Qt's edited document: <details> rebuilt with their hidden
        content, 🔊 links back to [sound:…] tags, display markers removed."""
        if not self.toPlainText().strip(" \n" + _ZWSP):
            return ""
        sections = list(BeautifulSoup(self._html, "html.parser").find_all("details"))
        soup = BeautifulSoup(self.toHtml(), "html.parser")
        body = soup.body or soup
        for anchor in list(body.select('a[href^="section:"]')):
            index = int(anchor["href"].split(":", 1)[1])
            header = anchor.find_parent("p")
            end = body.find("a", attrs={"name": f"section-end:{index}"})
            if index >= len(sections) or header is None or end is None:
                continue
            end_block = end
            while end_block.parent is not header.parent:
                end_block = end_block.parent
            marker = end.next_sibling
            if isinstance(marker, str) and marker.startswith(_ZWSP):
                marker.replace_with(str(marker)[1:])
            # Qt can put what follows a section (a picture, say) in its last line: that stays.
            trailing, node = [], end
            while node is not end_block:
                trailing += [sibling.extract() for sibling in list(node.next_siblings)]
                node = node.parent
            end.decompose()
            details = sections[index]
            summary = details.find("summary", recursive=False)
            if index in self._expanded:   # the visible, possibly edited content replaces it
                details.clear()
                if summary:
                    details.append(summary)
            if end_block is not header:
                sibling = header.next_sibling
                while sibling is not None:
                    following = sibling.next_sibling
                    at_end = sibling is end_block
                    if index in self._expanded:
                        details.append(sibling.extract())
                    else:
                        sibling.extract()
                    if at_end:
                        break
                    sibling = following
            header.replace_with(details)
            details.insert_after(*[part for part in trailing if str(part).strip()])
        for anchor in body.select('a[href^="sound:"]'):
            # Text typed next to 🔊 can join its link: keep it, only the icon is the tag.
            anchor.insert_before(f"[sound:{anchor['href'][len('sound:'):]}]")
            icon = anchor.find(string=lambda text: "🔊" in text)
            if icon is not None:
                icon.replace_with(str(icon).replace("🔊", "", 1))
            anchor.unwrap()
        for text in list(body.find_all(string=lambda text: _ZWSP in text)):   # markers Qt moved
            text.replace_with(str(text).replace(_ZWSP, ""))
        wrapper = BeautifulSoup(FIELD_WRAPPER + "</div>", "html.parser").div
        for child in list(body.children):
            wrapper.append(child.extract())
        return str(wrapper)
