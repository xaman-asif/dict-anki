"""Rich text for the Insert form: an editor on Qt's QTextEdit, its format bar,
the pictures it holds, and the card HTML it gives (card_items).

Pasting keeps the source's formatting: fonts, sizes, text colours, highlights,
bold, italic, underline, strikethrough, sub/superscript, links, lists, tables
and pictures. Only the pasted page's own colours go: the colour most of the
pasted text has, and the background behind most of it, when that is a grey
(black and white included), so the text takes the card's colours. Ctrl+Shift+V
pastes plain text. Page layout (columns, floating boxes) never comes along, and
links are kept only to web pages and e-mail addresses.

Pictures pasted, dropped or opened from a file are media files named after
their content (dict_anki_pic_…); a picture a pasted page only links to is
downloaded then. The editor is dark: text it can't show readably (dark text,
its own light text on a light highlight) shows lighter or darker there, and
large pictures smaller, while card_items() gives the real colours and sizes."""
import base64
import hashlib
import re
import time
from collections import Counter
from html import escape
from itertools import groupby
from pathlib import Path
from urllib.parse import unquote_to_bytes

import requests
from PyQt6.QtCore import QBuffer, QIODevice, QMimeData, QPointF, QRectF, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QAction, QColor, QFont, QFontMetrics, QGuiApplication, QImage, QKeySequence, QPainter, QPalette, QPixmap,
    QShortcut, QTextCharFormat, QTextCursor, QTextDocument, QTextDocumentFragment, QTextFormat, QTextImageFormat,
    QTextListFormat, QTextTable,
)
from PyQt6.QtWidgets import QApplication, QColorDialog, QFileDialog, QHBoxLayout, QTextEdit, QToolButton, QWidget

from cards import BLOCK_ITEM, join_lines

PICTURE_PREFIX = "dict_anki_pic_"   # not dict_anki_img_: the preview's picture choice leaves these alone
PICTURE_FILTER = "Pictures (*.png *.jpg *.jpeg *.gif *.webp *.bmp)"
_MAX_BYTES = 15 * 1024 * 1024
_MAX_DOWNLOADS = 12        # pictures a paste downloads at most
_DOWNLOAD_SECONDS = 15     # for all of a paste's downloads
_SHOWN = (320.0, 200.0)    # the most room a picture takes in the editor
_CHIP = (32.0, 20.0)      # a compact editor's picture: thumbnail width at most, height
_CHIP_TEXT = 180           # its title at most (px)
_OBJECT = "￼"            # a picture (or other object) in a QTextDocument
_LINE_SEPARATOR = " "    # <br> or Shift+Enter: a new line within a paragraph
_OWN_FORMAT = "application/x-dict-anki-rich-html"   # copied from these editors: card colours already
# Display-only adjustments keep what the card gets in format properties of their own.
_USER = QTextFormat.Property.UserProperty.value
_CARD_COLOR = _USER + 1    # the card's text colour where the editor shows another ("" = the card's own)
_CARD_WIDTH = _USER + 2    # a picture's size on the card (0 = its own)
_CARD_HEIGHT = _USER + 3
_EDITOR_BACKGROUND = QColor("#3c3c3c")
_EDITOR_TEXT = QColor("#d4d4d4")
_DARK_TEXT = QColor("#1e1e1e")
_STYLE = ("QTextEdit { border: 1px solid #3c3c3c; border-radius: 4px; padding: 4px 8px;"
          " background-color: #3c3c3c; color: #d4d4d4; font-size: 14px; }"
          " QTextEdit:focus { border-color: #0078d4; }")
BAR_STYLE = ("QToolButton { border: 1px solid #3c3c3c; border-radius: 3px; background-color: #2d2d2d;"
              " color: #d4d4d4; min-width: 26px; min-height: 22px; padding: 0 4px; }"
              " QToolButton:hover { border-color: #606060; }"
              " QToolButton:checked { background-color: #094771; border-color: #0078d4; }")
_GENERIC_FONTS = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui"}
_SIZE_WORDS = {-2: "x-small", -1: "small", 0: "medium", 1: "large", 2: "x-large", 3: "xx-large", 4: "xxx-large"}
_LISTS = {
    QTextListFormat.Style.ListDisc: ("ul", ""),
    QTextListFormat.Style.ListCircle: ("ul", "circle"),
    QTextListFormat.Style.ListSquare: ("ul", "square"),
    QTextListFormat.Style.ListDecimal: ("ol", ""),
    QTextListFormat.Style.ListLowerAlpha: ("ol", "lower-alpha"),
    QTextListFormat.Style.ListUpperAlpha: ("ol", "upper-alpha"),
    QTextListFormat.Style.ListLowerRoman: ("ol", "lower-roman"),
    QTextListFormat.Style.ListUpperRoman: ("ol", "upper-roman"),
}


# ── pictures ─────────────────────────────────────────────────────────────

def picture_bytes(image: QImage) -> tuple[bytes, str]:
    """A picture without a file as one: photos as JPEG keep the note small, PNG keeps transparency."""
    kind = "png" if image.hasAlphaChannel() else "jpg"
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG" if kind == "png" else "JPG", -1 if kind == "png" else 90)
    return bytes(buffer.data()), kind


def _picture_kind(data: bytes) -> str | None:
    """The file type of a picture a card can show as it is."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith(b"BM"):
        return "bmp"
    return None


class Pictures:
    """The pictures in a form's editors: media name → bytes, and a title for
    each (its file name, or "Pasted picture"). Shared, so a picture pasted twice
    or copied between inputs is one file in Anki."""
    def __init__(self):
        self.data: dict[str, bytes] = {}
        self.titles: dict[str, str] = {}
        self._images: dict[str, QImage] = {}

    def add(self, data: bytes, title: str = "") -> str | None:
        """The media name of a picture's bytes; None when they aren't a picture
        (or are a page's 1-pixel placeholder)."""
        image = QImage.fromData(data)
        if image.isNull() or image.width() * image.height() <= 4:
            return None
        kind = _picture_kind(data)
        if kind is None:   # a format Qt reads but a card might not (TIFF, ICO…)
            data, kind = picture_bytes(image)
        name = f"{PICTURE_PREFIX}{hashlib.sha1(data).hexdigest()[:16]}.{kind}"
        self.data[name] = data
        self.titles[name] = title or self.titles.get(name) or "Picture"
        self._images[name] = image
        return name

    def add_image(self, image: QImage, title: str = "Pasted picture") -> str | None:
        return None if image.isNull() else self.add(picture_bytes(image)[0], title)

    def image(self, name: str) -> QImage | None:
        return self._images.get(name)


def _title(src: str) -> str:
    """A pasted picture's title: its file name, or "Pasted picture"."""
    if not src or src.startswith("data:"):
        return "Pasted picture"
    return QUrl(src).fileName() or Path(src).name or "Pasted picture"


class _Budget:
    """How much more a paste may download."""
    def __init__(self):
        self.deadline = time.monotonic() + _DOWNLOAD_SECONDS
        self.downloads = _MAX_DOWNLOADS


def _source_bytes(src: str, budget: _Budget) -> bytes | None:
    """A pasted picture's bytes: from a data: URL, a local file (a program's
    temporary copy) or the web."""
    if src.startswith("data:"):
        header, _comma, payload = src.partition(",")
        try:
            return base64.b64decode(payload) if ";base64" in header else unquote_to_bytes(payload)
        except ValueError:
            return None
    url = QUrl(src)
    path = url.toLocalFile() if url.isLocalFile() else src if re.match(r"[A-Za-z]:[\\/]", src) else ""
    if path:
        try:
            file = Path(path)
            return file.read_bytes() if file.is_file() and file.stat().st_size <= _MAX_BYTES else None
        except OSError:
            return None
    if url.scheme() not in ("http", "https"):
        return None
    left = budget.deadline - time.monotonic()
    if budget.downloads <= 0 or left <= 0:
        return None
    budget.downloads -= 1
    try:
        with requests.get(src, timeout=(min(4.0, left), min(8.0, left)), stream=True,
                          headers={"User-Agent": "dict-anki/1.0"}) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(65536):
                data += chunk
                if len(data) > _MAX_BYTES or time.monotonic() > budget.deadline:
                    return None
            return bytes(data)
    except requests.RequestException:
        return None


def _card_size(image: QImage, width: float, height: float) -> tuple[float, float]:
    """The size a picture has on the card: `width` × `height`, either one from
    the other, or (both 0) its own."""
    natural_w, natural_h = max(1, image.width()), max(1, image.height())
    if width and not height:
        return width, width * natural_h / natural_w
    if height and not width:
        return height * natural_w / natural_h, height
    return (width, height) if width else (natural_w, natural_h)


def _picture_format(name: str, shown: tuple[float, float], width: float, height: float) -> QTextImageFormat:
    """A picture the editor shows `shown` big; the card gets `width` × `height` (0: its own size)."""
    picture = QTextImageFormat()
    picture.setName(name)
    picture.setWidth(shown[0])
    picture.setHeight(shown[1])
    picture.setProperty(_CARD_WIDTH, width)
    picture.setProperty(_CARD_HEIGHT, height)
    return picture


def _chip_image(image: QImage, title: str, ratio: float) -> QImage:
    """A one-line stand-in for a picture: a small thumbnail with its title beside it."""
    font = QFont()
    font.setPixelSize(12)
    metrics = QFontMetrics(font)
    text = metrics.elidedText(title, Qt.TextElideMode.ElideMiddle, _CHIP_TEXT)
    thumb = QImage(image).scaled(int(_CHIP[0] * ratio), int((_CHIP[1] - 4) * ratio), Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
    thumb_w = thumb.width() / ratio
    width = 3 + thumb_w + 6 + metrics.horizontalAdvance(text) + 8
    chip = QImage(int(width * ratio), int(_CHIP[1] * ratio), QImage.Format.Format_ARGB32_Premultiplied)
    chip.fill(Qt.GlobalColor.transparent)
    chip.setDevicePixelRatio(ratio)
    thumb.setDevicePixelRatio(ratio)
    painter = QPainter(chip)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor("#5a5a5a"))
    painter.setBrush(QColor("#2d2d2d"))
    painter.drawRoundedRect(QRectF(0.5, 0.5, width - 1, _CHIP[1] - 1), 4, 4)
    painter.drawImage(QPointF(3, (_CHIP[1] - thumb.height() / ratio) / 2), thumb)
    painter.setFont(font)
    painter.setPen(QColor("#d4d4d4"))
    painter.drawText(QRectF(3 + thumb_w + 6, 0, width, _CHIP[1]),
                     Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
    painter.end()
    return chip


# ── formats ──────────────────────────────────────────────────────────────

def _fragments(document: QTextDocument):
    """(position, length, text, format) of each run of text, table cells included."""
    block = document.begin()
    while block.isValid():
        runs = block.begin()
        while not runs.atEnd():
            fragment = runs.fragment()
            if fragment.isValid():
                yield fragment.position(), fragment.length(), fragment.text(), fragment.charFormat()
            runs += 1
        block = block.next()


def _apply(document: QTextDocument, changes, removals=(), join_undo: bool = False):
    """Set (position, length, format) changes, then remove (position, length) runs."""
    if not changes and not removals:
        return
    cursor = QTextCursor(document)
    if join_undo:
        cursor.joinPreviousEditBlock()   # one undo step with the edit that called for it
    else:
        cursor.beginEditBlock()
    for position, length, char_format in changes:
        cursor.setPosition(position)
        cursor.setPosition(position + length, QTextCursor.MoveMode.KeepAnchor)
        cursor.setCharFormat(char_format)
    for position, length in sorted(removals, reverse=True):
        cursor.setPosition(position)
        cursor.setPosition(position + length, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()
    cursor.endEditBlock()


def _has_brush(char_format: QTextFormat, prop) -> bool:
    if not char_format.hasProperty(prop):
        return False
    brush = char_format.brushProperty(prop)
    return brush.style() != Qt.BrushStyle.NoBrush and brush.color().alpha() > 0


def _text_color(char_format: QTextFormat) -> QColor | None:
    """The text colour a format gives on the card; None: the card's own."""
    if char_format.hasProperty(_CARD_COLOR):
        name = char_format.stringProperty(_CARD_COLOR)
        return QColor(name) if name else None
    if _has_brush(char_format, QTextFormat.Property.ForegroundBrush):
        return char_format.foreground().color()
    return None


def _background(char_format: QTextFormat) -> QColor | None:
    if _has_brush(char_format, QTextFormat.Property.BackgroundBrush):
        return char_format.background().color()
    return None


def _key(color: QColor | None) -> str:
    return color.name(QColor.NameFormat.HexArgb) if color is not None else ""


def _css_color(color: QColor) -> str:
    if color.alpha() == 255:
        return color.name()
    return f"rgba({color.red()},{color.green()},{color.blue()},{color.alpha() / 255:.2f})"


def _luminance(color: QColor) -> float:
    def channel(value: int) -> float:
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(color.red()) + 0.7152 * channel(color.green()) + 0.0722 * channel(color.blue())


def _contrast(a: QColor, b: QColor) -> float:
    lighter, darker = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _neutral(color: QColor) -> bool:
    """Black, white or a grey: a page's colour rather than formatting."""
    return color.hslSaturationF() < 0.15 or not 0.08 <= color.lightnessF() <= 0.95


def _shown(color: QColor | None, background: QColor | None) -> QColor | None:
    """The colour text shows in the dark editor: `color` (None: the editor's own)
    made lighter or darker until it reads on its background."""
    behind = background or _EDITOR_BACKGROUND
    if color is None:
        return None if _contrast(_EDITOR_TEXT, behind) >= 4.5 else _DARK_TEXT
    hue, saturation = max(0.0, color.hslHueF()), color.hslSaturationF()
    lightness, alpha = color.lightnessF(), color.alphaF()
    lighten = _luminance(behind) < 0.18
    shown = color
    while _contrast(shown, behind) < 4.5 and (lightness < 1 if lighten else lightness > 0):
        lightness = min(1.0, lightness + 0.05) if lighten else max(0.0, lightness - 0.05)
        shown = QColor.fromHslF(hue, saturation, lightness, alpha)
    return shown


def _readable(char_format: QTextCharFormat) -> QTextCharFormat | None:
    """`char_format` as the dark editor shows it, the card's colour kept aside;
    None when it shows as it is."""
    if char_format.isImageFormat():
        return None
    card = _text_color(char_format)
    shown = _shown(card, _background(char_format))
    current = char_format.foreground().color() if _has_brush(
        char_format, QTextFormat.Property.ForegroundBrush) else None
    aside = shown is not None and _key(shown) != _key(card)
    if _key(current) == _key(shown) and char_format.hasProperty(_CARD_COLOR) == aside and (
            not aside or char_format.stringProperty(_CARD_COLOR) == _key(card)):
        return None
    readable = QTextCharFormat(char_format)
    if shown is None:
        readable.clearForeground()
    else:
        readable.setForeground(shown)
    if aside:
        readable.setProperty(_CARD_COLOR, _key(card))
    else:
        readable.clearProperty(_CARD_COLOR)
    return readable


def show_readably(document: QTextDocument, join_undo: bool = False):
    changes = []
    for position, length, _text, char_format in list(_fragments(document)):
        readable = _readable(char_format)
        if readable is not None:
            changes.append((position, length, readable))
    _apply(document, changes, join_undo=join_undo)


def _drop_page_colors(document: QTextDocument):
    """Drop the pasted page's own text colour and background: the ones most of
    its text has, when grey, black or white. A highlight or coloured word stays."""
    colors, backgrounds, runs = Counter(), Counter(), list(_fragments(document))
    for _position, _length, text, char_format in runs:
        visible = len("".join(text.replace(_OBJECT, "").split()))
        if visible and not char_format.isImageFormat():
            colors[_key(_text_color(char_format))] += visible
            backgrounds[_key(_background(char_format))] += visible
    page_color = colors.most_common(1)[0][0] if colors else ""
    page_background = backgrounds.most_common(1)[0][0] if backgrounds else ""
    page_color = page_color if page_color and _neutral(QColor(page_color)) else ""
    page_background = page_background if page_background and _neutral(QColor(page_background)) else ""
    changes = []
    for position, length, _text, char_format in runs:
        drop_color = page_color and _key(_text_color(char_format)) == page_color
        drop_background = page_background and _key(_background(char_format)) == page_background
        if drop_color or drop_background:
            plain = QTextCharFormat(char_format)
            if drop_color:
                plain.clearForeground()
                plain.clearProperty(_CARD_COLOR)
            if drop_background:
                plain.clearBackground()
            changes.append((position, length, plain))
    _apply(document, changes)


def _safe_href(href: str) -> bool:
    return QUrl(href).scheme().lower() in ("http", "https", "mailto")


def _clean_links(document: QTextDocument):
    """Links only to web pages and e-mail addresses (no javascript:, no files).
    A link taken out loses the blue underline Qt gave it, not the page's own colour."""
    link_color = _key(QGuiApplication.palette().color(QPalette.ColorRole.Link))
    changes = []
    for position, length, _text, char_format in list(_fragments(document)):
        if char_format.isAnchor() and not _safe_href(char_format.anchorHref()):
            unlinked = QTextCharFormat(char_format)
            unlinked.setAnchor(False)
            unlinked.clearProperty(QTextFormat.Property.AnchorHref)
            if _key(_text_color(char_format)) == link_color:
                unlinked.clearForeground()
                unlinked.setUnderlineStyle(QTextCharFormat.UnderlineStyle.NoUnderline)
            changes.append((position, length, unlinked))
    _apply(document, changes)


def _take_pictures(document: QTextDocument, pictures: Pictures, budget: _Budget, picture_format) -> int:
    """Each pasted picture as one of `pictures` (shown as `picture_format(name,
    width, height)` makes it), fetched by its address, or removed; the number
    that couldn't be fetched."""
    names, changes, removals, missing = {}, [], [], 0
    for position, length, _text, char_format in list(_fragments(document)):
        if not char_format.isImageFormat():
            continue
        source = char_format.toImageFormat()
        src = source.name()
        if src not in names:
            data = None if src in pictures.data else _source_bytes(src, budget)
            names[src] = src if src in pictures.data else pictures.add(data, _title(src)) if data else None
            if names[src] is None and data is None and src and not src.startswith("data:"):
                missing += 1
        name = names[src]
        if name is None:
            removals.append((position, length))
        else:
            changes.append((position, length, picture_format(name, source.width(), source.height())))
    _apply(document, changes, removals)
    return missing


def plain_text(document: QTextDocument) -> str:
    return document.toPlainText().replace(_OBJECT, "").replace(_LINE_SEPARATOR, "\n")


# ── card HTML ────────────────────────────────────────────────────────────

def card_items(document: QTextDocument) -> list[str]:
    """The document as card HTML: an item per paragraph (inline HTML, a <br>
    for each line break), list or table, with the card's colours and sizes."""
    items, list_blocks = [], []

    def flush():
        if list_blocks:
            items.append(_list_html(list_blocks))
            list_blocks.clear()

    parts = document.rootFrame().begin()
    while not parts.atEnd():
        frame, block = parts.currentFrame(), parts.currentBlock()
        if isinstance(frame, QTextTable):
            flush()
            items.append(_table_html(frame))
        elif frame is None and block.isValid():
            if block.textList() is not None:
                list_blocks.append(block)
            else:
                flush()
                items.append(_inline_html(block))
        parts += 1
    flush()
    return items


def items_html(items) -> str:
    """Card items as HTML that QTextEdit reads back as the same paragraphs, lists and tables."""
    return "".join(item if BLOCK_ITEM.match(item) else f'<p style="margin:0">{item}</p>' for item in items)


def clipboard_mime(document: QTextDocument) -> QMimeData:
    """`document` as other programs get it: inline HTML, <br> only between lines.
    Qt's own clipboard HTML wraps even one word in <p>, which Anki pastes as a
    <div>; a TTS add-on reads that as a line break and puts it in the clip's name."""
    items = card_items(document)
    while items and not items[0]:
        items.pop(0)
    while items and not items[-1]:
        items.pop()
    mime = QMimeData()
    mime.setHtml(join_lines(items))
    mime.setText(plain_text(document).strip("\n"))
    return mime


def emphasis_mime(document: QTextDocument) -> QMimeData:
    """`document`'s text with only its emphasis (<b>, <i>, <sup>…): no colours,
    sizes or tables, a line per paragraph or table cell. HTML only if there is any."""
    lines, texts = [], []
    block = document.begin()
    while block.isValid():
        text = block.text().replace("\xa0", " ").replace(_LINE_SEPARATOR, "\n")
        if text.strip():
            html = ""
            fragments = block.begin()
            while not fragments.atEnd():
                fragment = fragments.fragment()
                piece = escape(fragment.text().replace("\xa0", " "), quote=False)
                html += _tagged(piece, fragment.charFormat()).replace(_LINE_SEPARATOR, "<br>")
                fragments += 1
            lines.append(html)
            texts.append(text)
        block = block.next()
    mime = QMimeData()
    mime.setText("\n".join(texts))
    if any(re.search(r"<(?!br>)", line) for line in lines):
        mime.setHtml("<br>".join(lines))
    return mime


def _inline_html(block) -> str:
    """A paragraph as inline HTML; neighbouring runs with the same style share one <span>."""
    runs = []   # (link, style, html)
    fragments = block.begin()
    while not fragments.atEnd():
        fragment = fragments.fragment()
        if fragment.isValid():
            char_format = fragment.charFormat()
            text = fragment.text()
            style = ""
            if char_format.isImageFormat():
                html = _picture_html(char_format.toImageFormat()) * text.count(_OBJECT)
            else:
                style = _style(char_format)
                html = "<br>".join(_tagged(escape(piece, quote=False), char_format)
                                   for piece in text.replace(_OBJECT, "").split(_LINE_SEPARATOR))
            link = char_format.anchorHref() if char_format.isAnchor() else ""
            runs.append((link if _safe_href(link) else "", style, html))
        fragments += 1
    out = []
    for link, linked in groupby(runs, key=lambda run: run[0]):
        parts = []
        for style, styled in groupby(linked, key=lambda run: run[1]):
            html = "".join(run[2] for run in styled)
            parts.append(f'<span style="{style}">{html}</span>' if style and html else html)
        html = "".join(parts)
        out.append(f'<a href="{escape(link, quote=True)}">{html}</a>' if link else html)
    return "".join(out)


def _tagged(html: str, char_format: QTextCharFormat) -> str:
    if not html:
        return html
    tags = []
    if char_format.fontWeight() >= QFont.Weight.DemiBold.value:
        tags.append("b")
    if char_format.fontItalic():
        tags.append("i")
    if char_format.fontUnderline():
        tags.append("u")
    if char_format.fontStrikeOut():
        tags.append("s")
    alignment = char_format.verticalAlignment()
    if alignment == QTextCharFormat.VerticalAlignment.AlignSuperScript:
        tags.append("sup")
    elif alignment == QTextCharFormat.VerticalAlignment.AlignSubScript:
        tags.append("sub")
    for tag in reversed(tags):
        html = f"<{tag}>{html}</{tag}>"
    return html


def _style(char_format: QTextCharFormat) -> str:
    """The CSS of a run's font, size and colours."""
    styles = []
    families = char_format.fontFamilies() if char_format.hasProperty(QTextFormat.Property.FontFamilies) else None
    names = [name if name.casefold() in _GENERIC_FONTS else f"'{name}'"
             for name in families or [] if name and not re.search(r"['\"<>;\\]", name)]
    if names:
        styles.append("font-family:" + ",".join(names))
    if char_format.hasProperty(QTextFormat.Property.FontPixelSize):
        styles.append(f"font-size:{char_format.intProperty(QTextFormat.Property.FontPixelSize)}px")
    elif char_format.hasProperty(QTextFormat.Property.FontPointSize):
        styles.append(f"font-size:{char_format.fontPointSize():g}pt")
    elif char_format.hasProperty(QTextFormat.Property.FontSizeAdjustment):
        word = _SIZE_WORDS.get(char_format.intProperty(QTextFormat.Property.FontSizeAdjustment))
        if word:
            styles.append(f"font-size:{word}")
    capitals = char_format.fontCapitalization()
    if capitals == QFont.Capitalization.SmallCaps:
        styles.append("font-variant:small-caps")
    elif capitals in (QFont.Capitalization.AllUppercase, QFont.Capitalization.AllLowercase,
                      QFont.Capitalization.Capitalize):
        styles.append("text-transform:" + {QFont.Capitalization.AllUppercase: "uppercase",
                                           QFont.Capitalization.AllLowercase: "lowercase",
                                           QFont.Capitalization.Capitalize: "capitalize"}[capitals])
    if char_format.fontOverline():
        styles.append("text-decoration:overline")
    color, background = _text_color(char_format), _background(char_format)
    if color is not None:
        styles.append(f"color:{_css_color(color)}")
    if background is not None:
        styles.append(f"background-color:{_css_color(background)}")
    return ";".join(styles)


def _picture_html(picture: QTextImageFormat) -> str:
    name = picture.name()
    if not name.startswith(PICTURE_PREFIX):   # only pictures that go to Anki with the note
        return ""
    size = ""
    for attribute, prop, fallback in (("width", _CARD_WIDTH, picture.width()), ("height", _CARD_HEIGHT, picture.height())):
        value = picture.doubleProperty(prop) if picture.hasProperty(prop) else fallback
        if value > 0:
            size += f' {attribute}="{round(value)}"'
    return f'<img src="{escape(name, quote=True)}"{size}>'


def _list_html(blocks) -> str:
    """Blocks of one or more (nested) lists as <ul>/<ol>, deeper lists inside their item."""
    out, open_lists = [], []   # (list id, indent, tag)
    for block in blocks:
        text_list = block.textList()
        list_format = text_list.format()
        list_id, indent = text_list.objectIndex(), list_format.indent()
        while open_lists and (open_lists[-1][1] > indent
                              or open_lists[-1][1] == indent and open_lists[-1][0] != list_id):
            out.append(f"</li></{open_lists.pop()[2]}>")
        if open_lists and open_lists[-1][0] == list_id:
            out.append("</li><li>")
        else:
            tag, kind = _LISTS.get(list_format.style(), ("ul", ""))
            style = f' style="list-style-type:{kind}"' if kind else ""
            start = f' start="{list_format.start()}"' if tag == "ol" and list_format.start() != 1 else ""
            out.append(f"<{tag}{style}{start}><li>")
            open_lists.append((list_id, indent, tag))
        out.append(_inline_html(block))
    while open_lists:
        out.append(f"</li></{open_lists.pop()[2]}>")
    return "".join(out)


def _table_html(table: QTextTable) -> str:
    table_format = table.format()
    border = table_format.border()
    border_color = (table_format.borderBrush().color()
                    if table_format.borderBrush().style() != Qt.BrushStyle.NoBrush else QColor("#888888"))
    padding = table_format.cellPadding()
    rows = []
    for row in range(table.rows()):
        cells = []
        for column in range(table.columns()):
            cell = table.cellAt(row, column)
            if cell.row() != row or cell.column() != column:   # covered by a spanning cell
                continue
            attributes = (f' rowspan="{cell.rowSpan()}"' if cell.rowSpan() > 1 else "") + (
                f' colspan="{cell.columnSpan()}"' if cell.columnSpan() > 1 else "")
            styles = []
            if border > 0:
                styles.append(f"border:{border:g}px solid {_css_color(border_color)}")
            if padding > 0:
                styles.append(f"padding:{padding:g}px")
            background = _background(cell.format())
            if background is not None:
                styles.append(f"background-color:{_css_color(background)}")
            style = f' style="{";".join(styles)}"' if styles else ""
            lines, block = [], cell.firstCursorPosition().block()
            last = cell.lastCursorPosition().position()
            while block.isValid() and block.position() <= last:
                lines.append(_inline_html(block))
                block = block.next()
            cells.append(f"<td{attributes}{style}>{join_lines(lines)}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return '<table style="border-collapse:collapse">' + "".join(rows) + "</table>"


# ── the editor ───────────────────────────────────────────────────────────

class RichTextEdit(QTextEdit):
    """Rich text; Ctrl+B, Ctrl+I and Ctrl+U format. Pasting (or dropping) keeps
    the source's formatting and pictures, Ctrl+Shift+V pastes plain text, and
    copying gives the card's HTML. Pictures come only from `pictures`, never
    from files or the network once in. `compact`: each picture shows as a
    one-line chip, a small thumbnail with its title beside it (the card still
    gets the picture)."""
    problem = pyqtSignal(str)   # what a paste or picture couldn't bring in; "" when all came in

    def __init__(self, pictures: Pictures | None = None, compact: bool = False, parent=None):
        super().__init__(parent)
        self.pictures = pictures if pictures is not None else Pictures()
        self.compact = compact
        self._chips: dict[str, QImage] = {}
        self.setTabChangesFocus(True)
        self.setStyleSheet(_STYLE)
        for keys, action in ((QKeySequence.StandardKey.Bold, self.toggle_bold),
                             (QKeySequence.StandardKey.Italic, self.toggle_italic),
                             (QKeySequence.StandardKey.Underline, self.toggle_underline),
                             (QKeySequence("Ctrl+Shift+V"), self.paste_plain)):
            QShortcut(keys, self, activated=action, context=Qt.ShortcutContext.WidgetShortcut)

    def loadResource(self, kind, url):
        if kind == QTextDocument.ResourceType.ImageResource.value:
            name = url.toString()
            image = self.pictures.image(name)
            if image is not None and self.compact:
                return self._chip(name)
            return image
        return None

    def _chip(self, name: str) -> QImage:
        if name not in self._chips:
            self._chips[name] = _chip_image(self.pictures.image(name), self.pictures.titles.get(name, "Picture"),
                                      max(1.0, self.devicePixelRatioF()))
        return self._chips[name]

    def picture_format(self, name: str, width: float = 0, height: float = 0) -> QTextImageFormat:
        """Picture `name` as this editor shows it: at most _SHOWN, or (compact) a
        chip; the card gets `width` × `height` (0: its own size)."""
        width, height = max(0.0, float(width or 0)), max(0.0, float(height or 0))
        if self.compact:
            chip = self._chip(name)
            shown = (chip.width() / chip.devicePixelRatio(), chip.height() / chip.devicePixelRatio())
        else:
            w, h = _card_size(self.pictures.image(name), width, height)
            scale = min(1.0, _SHOWN[0] / w, _SHOWN[1] / h)
            shown = (w * scale, h * scale)
        picture = _picture_format(name, shown, width, height)
        if self.compact:   # centred on the line, so a chip doesn't make the line taller than one
            picture.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignMiddle)
        return picture

    # formatting

    def toggle_bold(self):
        bold = self.fontWeight() >= QFont.Weight.DemiBold.value
        self.setFontWeight((QFont.Weight.Normal if bold else QFont.Weight.Bold).value)

    def toggle_italic(self):
        self.setFontItalic(not self.fontItalic())

    def toggle_underline(self):
        self.setFontUnderline(not self.fontUnderline())

    def toggle_strikeout(self):
        char_format = QTextCharFormat()
        char_format.setFontStrikeOut(not self.currentCharFormat().fontStrikeOut())
        self.mergeCurrentCharFormat(char_format)

    def set_color(self, color: QColor):
        char_format = QTextCharFormat()
        char_format.setForeground(color)
        char_format.setProperty(_CARD_COLOR, _key(color))
        self.mergeCurrentCharFormat(char_format)
        self._show_readably()

    def set_highlight(self, color: QColor):
        char_format = QTextCharFormat()
        char_format.setBackground(color)
        self.mergeCurrentCharFormat(char_format)
        self._show_readably()

    def clear_formatting(self):
        """The selection (or what is typed next) as plain text."""
        cursor = self.textCursor()
        if cursor.hasSelection():
            cursor.setCharFormat(QTextCharFormat())
        self.setCurrentCharFormat(QTextCharFormat())

    def _show_readably(self):
        show_readably(self.document(), join_undo=True)
        if not self.textCursor().hasSelection():   # with one, setCurrentCharFormat would restyle it all
            readable = _readable(self.currentCharFormat())
            if readable is not None:
                self.setCurrentCharFormat(readable)

    # content

    def set_card_html(self, html: str):
        """Content from card_items() HTML (see items_html), its pictures from `pictures`."""
        document = QTextDocument()
        document.setHtml(html)
        fragment = self._prepared(document, own=True, problems=[])
        self.clear()
        self.textCursor().insertFragment(fragment)

    def insert_picture_file(self, path: str) -> bool:
        problems = []
        name = self._picture_file(path, problems)
        if name:
            self._insert_pictures([name])
        self.problem.emit("; ".join(problems))
        return name is not None

    def choose_picture(self):
        path, _filter = QFileDialog.getOpenFileName(self, "Insert a picture", "", PICTURE_FILTER + ";;All files (*)")
        if path:
            self.insert_picture_file(path)

    def paste_plain(self):
        """The clipboard's text in the format where it goes."""
        mime = QApplication.clipboard().mimeData()
        if mime is not None and mime.hasText():
            self.textCursor().insertText(mime.text())
            self.ensureCursorVisible()

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu(event.pos())
        actions = menu.actions()
        paste = next((index for index, action in enumerate(actions)
                      if action.text().replace("&", "").startswith("Paste")), None)
        plain = QAction("Paste as plain text\tCtrl+Shift+V", menu)
        mime = QApplication.clipboard().mimeData()
        plain.setEnabled(not self.isReadOnly() and mime is not None and mime.hasText())
        plain.triggered.connect(self.paste_plain)
        if paste is not None and paste + 1 < len(actions):
            menu.insertAction(actions[paste + 1], plain)
        else:
            menu.addAction(plain)
        menu.exec(event.globalPos())
        menu.deleteLater()

    # clipboard and drops

    def canInsertFromMimeData(self, source) -> bool:
        return source.hasUrls() or source.hasImage() or super().canInsertFromMimeData(source)

    def createMimeDataFromSelection(self) -> QMimeData:
        """The selection as the card's HTML (its real colours and sizes); for
        these editors also with its paragraphs."""
        fragment = self.textCursor().selection()
        document = QTextDocument()
        QTextCursor(document).insertFragment(fragment)
        mime = clipboard_mime(document)
        mime.setData(_OWN_FORMAT, items_html(card_items(document)).encode())
        return mime

    def insertFromMimeData(self, source):
        problems = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)   # a paste may download pictures
        try:
            self._insert(source, problems)
        finally:
            QApplication.restoreOverrideCursor()
        self.ensureCursorVisible()
        self.problem.emit("; ".join(problems))

    def _insert(self, source, problems: list[str]):
        files = [url.toLocalFile() for url in source.urls() if url.isLocalFile()] if source.hasUrls() else []
        own = source.hasFormat(_OWN_FORMAT)
        if own or source.hasHtml():
            document = QTextDocument()
            document.setHtml(bytes(source.data(_OWN_FORMAT)).decode() if own else source.html())
            text = document.toPlainText()
            if source.hasImage() and text.count(_OBJECT) == 1 and not text.replace(_OBJECT, "").strip():
                # "Copy image": the picture itself, not a download of its address.
                src = next((char_format.toImageFormat().name() for *_run, char_format in _fragments(document)
                            if char_format.isImageFormat()), "")
                name = self.pictures.add_image(_qimage(source.imageData()), _title(src))
                if name:
                    self._insert_pictures([name])
                    return
            self.textCursor().insertFragment(self._prepared(document, own, problems))
        elif files:   # copied in the file manager, or dropped
            names = [name for name in (self._picture_file(path, problems) for path in files) if name]
            self._insert_pictures(names)
        elif source.hasImage():   # a screenshot, or a picture copied in a program
            name = self.pictures.add_image(_qimage(source.imageData()))
            if name:
                self._insert_pictures([name])
            else:
                problems.append("The clipboard's picture couldn't be read")
        elif source.hasText():
            self.textCursor().insertText(source.text())

    def _prepared(self, document: QTextDocument, own: bool, problems: list[str]) -> QTextDocumentFragment:
        missing = _take_pictures(document, self.pictures, _Budget(), self.picture_format)
        if missing:
            problems.append(f"{missing} picture{'s' if missing > 1 else ''} couldn't be downloaded")
        _clean_links(document)
        if not own:
            _drop_page_colors(document)
        show_readably(document)
        return QTextDocumentFragment(document)

    def _picture_file(self, path: str, problems: list[str]) -> str | None:
        file = Path(path)
        try:
            data = file.read_bytes() if file.stat().st_size <= _MAX_BYTES else b""
        except OSError as exc:
            problems.append(f"Couldn't read {file.name}: {exc.strerror or exc}")
            return None
        name = self.pictures.add(data, file.name) if data else None
        if name is None:
            problems.append(f"{file.name} isn't a picture this app can show" if data
                            else f"{file.name} is over {_MAX_BYTES // (1024 * 1024)} MB")
        return name

    def _insert_pictures(self, names: list[str]):
        if not names:
            return
        text_format = self.currentCharFormat()
        cursor = self.textCursor()
        cursor.beginEditBlock()
        for index, name in enumerate(names):
            if index:
                cursor.insertText(" ", text_format)
            cursor.insertImage(self.picture_format(name))
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self.setCurrentCharFormat(text_format)   # typing goes on as text, not as the picture


def _qimage(data) -> QImage:
    if isinstance(data, QPixmap):
        return data.toImage()
    return data if isinstance(data, QImage) else QImage()


class FormatBar(QWidget):
    """Bold, italic, underline, strikethrough, text colour, highlight, a picture
    from a file and clear for a RichTextEdit; the toggles follow the cursor."""
    def __init__(self, editor: RichTextEdit, parent=None):
        super().__init__(parent)
        self.editor = editor
        self.setStyleSheet(BAR_STYLE)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        def button(text: str, tip: str, action, checkable=False, font=None) -> QToolButton:
            tool = QToolButton()
            tool.setText(text)
            tool.setToolTip(tip)
            tool.setCheckable(checkable)
            tool.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # the editor keeps its selection
            if font:
                tool.setFont(font)
            tool.clicked.connect(action)
            layout.addWidget(tool)
            return tool

        def font(**style) -> QFont:
            styled = QFont(self.font())
            for name, value in style.items():
                getattr(styled, name)(value)
            return styled

        self.bold = button("B", "Bold (Ctrl+B)", editor.toggle_bold, True, font(setBold=True))
        self.italic = button("I", "Italic (Ctrl+I)", editor.toggle_italic, True, font(setItalic=True))
        self.underline = button("U", "Underline (Ctrl+U)", editor.toggle_underline, True, font(setUnderline=True))
        self.strikeout = button("S", "Strikethrough", editor.toggle_strikeout, True, font(setStrikeOut=True))
        self.color = button("A", "Text colour", self._pick_color)
        self.color.setStyleSheet("QToolButton { color: #f48771; font-weight: bold; }")
        self.highlight = button("ab", "Highlight", self._pick_highlight)
        self.highlight.setStyleSheet("QToolButton { background-color: #c8a800; color: #1e1e1e; }")
        self.picture = button("🖼", "Insert a picture from this computer (or paste or drop one)", editor.choose_picture)
        self.clear = button("Tx", "Clear formatting", editor.clear_formatting)
        layout.addStretch()
        editor.currentCharFormatChanged.connect(self._follow)

    def _follow(self, char_format: QTextCharFormat):
        self.bold.setChecked(char_format.fontWeight() >= QFont.Weight.DemiBold.value)
        self.italic.setChecked(char_format.fontItalic())
        self.underline.setChecked(char_format.fontUnderline())
        self.strikeout.setChecked(char_format.fontStrikeOut())

    def set_color(self, color: QColor):
        self.editor.set_color(color)

    def set_highlight(self, color: QColor):
        self.editor.set_highlight(color)

    def _pick_color(self):
        color = QColorDialog.getColor(QColor("#d00000"), self, "Text colour")
        if color.isValid():
            self.set_color(color)

    def _pick_highlight(self):
        color = QColorDialog.getColor(QColor("#ffeb3b"), self, "Highlight colour")
        if color.isValid():
            self.set_highlight(color)
