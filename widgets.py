"""Shared Qt widgets and HTML-to-text helpers."""
import re

from bs4 import BeautifulSoup, Comment
from PyQt6.QtCore import Qt, QSize, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QFont, QFontMetrics, QKeySequence, QTextDocument
from PyQt6.QtWidgets import QLabel, QLineEdit, QPushButton, QSizePolicy, QTextBrowser, QComboBox


def primary(btn: QPushButton) -> QPushButton:
    btn.setProperty("class", "primary")
    btn.style().unpolish(btn)
    btn.style().polish(btn)
    return btn


class ContentLabel(QLabel):
    """Selectable application content, unlike static UI labels."""
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                     | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)


class CopyableComboBox(QComboBox):
    """Read-only selection with native text selection and copy shortcuts."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(True)
        self.lineEdit().setReadOnly(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)


class AutoFitLabel(ContentLabel):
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


class FitLineEdit(QLineEdit):
    """Include current text width in the dialog's size hint."""
    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.textChanged.connect(self.updateGeometry)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        margins = self.textMargins()
        width = self.fontMetrics().horizontalAdvance(self.text()) + margins.left() + margins.right() + 24
        return QSize(max(hint.width(), width), hint.height())


def plain_html(html: str) -> str:
    document = QTextDocument()
    document.setHtml(html)
    return document.toPlainText()


def strip_sound_tags(text: str) -> str:
    return re.sub(r"\s*\[sound:[^\]]*\]", "", text).strip()


def spoken_german(html: str) -> str:
    headword = plain_html(strip_sound_tags(html)).strip().partition("\n")[0]
    return re.sub(r"\s*\([^()]*\)\s*$", "", headword).strip()


class HtmlView(QTextBrowser):
    """Render and edit field HTML with independent toggles for details sections."""
    edited = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setReadOnly(False)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction
                                     | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._html = ""
        self._expanded: set[int] = set()
        self._loading = False
        self._history: list[str] = [""]
        self._history_index = 0
        self.anchorClicked.connect(self._toggle)
        self.textChanged.connect(self._handle_text_changed)

    def set_content(self, html: str, record: bool = False):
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

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu()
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

    def _toggle(self, url):
        if url.scheme() == "section" and url.path().isdigit():
            index = int(url.path())
            self._expanded.symmetric_difference_update({index})
            self._render()
        elif url.scheme() == "https" and url.host() == "glosbe.com":
            QDesktopServices.openUrl(url)

    def _render(self):
        soup = BeautifulSoup(self._html, "html.parser")
        # Named anchors survive Qt rich-text edits; comments and details do not.
        for marker in soup.find_all(string=lambda text: isinstance(text, Comment)):
            if str(marker).strip() == "pronunciation":
                anchor = soup.new_tag("a", attrs={"name": "pronunciation"})
                anchor.string = "​"
                marker.replace_with(anchor)
        # QTextBrowser lacks details support; Anki still receives native HTML unchanged.
        for index, details in enumerate(soup.select("details")):
            summary = details.find("summary", recursive=False)
            label = summary.get_text(" ", strip=True) if summary else "Details"
            link = soup.new_tag("a", href=f"section:{index}", style="color:#9cdcfe")
            link.string = ("− " if index in self._expanded else "+ ") + label
            if summary:
                summary.decompose()
            if index not in self._expanded:
                details.clear()
            details.name = "div"
            header = soup.new_tag("p", style="margin:6px 0")
            header.append(link)
            details.insert(0, header)
            blocks = details.find_all(["p", "td", "th"])
            end = blocks[-1]
            end.append(soup.new_tag("a", attrs={"name": f"section-end:{index}"}))
            end.append("​")
        # Resize must not call setHtml: scrollbar layout can re-enter and append text.
        self._loading = True
        try:
            self.setHtml(str(soup))
        finally:
            self._loading = False

    def _handle_text_changed(self):
        if self._loading:
            return
        self._html = self._edited_html()
        self._record_edit()
        self.edited.emit(self._html)

    def _edited_html(self) -> str:
        """Recover native details from Qt edits without losing collapsed content."""
        original = BeautifulSoup(self._html, "html.parser")
        sections = list(original.select("details"))
        soup = BeautifulSoup(self.toHtml(), "html.parser")
        body = soup.body or soup
        for anchor in list(body.select('a[href^="section:"]')):
            index = int(anchor["href"].split(":", 1)[1])
            if index >= len(sections):
                continue
            header = anchor.find_parent("p")
            end = body.find("a", attrs={"name": f"section-end:{index}"})
            if header is None or end is None:
                continue
            end_block = end
            while end_block.parent is not header.parent:
                end_block = end_block.parent
            marker = end.next_sibling
            if isinstance(marker, str) and marker.startswith("​"):
                marker.replace_with(str(marker)[1:])
            end.decompose()
            details = sections[index]
            summary = details.find("summary", recursive=False)
            if index in self._expanded:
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
        for anchor in body.select('a[name="pronunciation"]'):
            marker = anchor.next_sibling
            if isinstance(marker, str) and marker.startswith("​"):
                marker.replace_with(str(marker)[1:])
            anchor.replace_with(Comment(" pronunciation "))
        style = soup.new_tag("div", style="text-align:center")
        for child in list(body.children):
            style.append(child.extract())
        return str(style)
