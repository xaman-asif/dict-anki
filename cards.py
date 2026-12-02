"""Card content and field templates, independent of Qt and network services.

Each Anki field gets a template of @tokens and anything typed between them, e.g.
"@German word, @English word". What is typed between tokens appears between them
(a new line in the template is a new line on the card), so word tokens are
inline content; example sentences and the declension are collapsed sections on
lines of their own. A token written /@ shows nothing but is still what a following @Audio
speaks ("/@German Sentence @Audio": sound only); "//" writes a "/".
render_field() turns a template into the HTML the preview starts from."""
import hashlib
import re
from html import escape, unescape

from bs4 import BeautifulSoup, NavigableString

TOKEN_HELP = {
    "German word": "Headword in its gender colour (masculine red, feminine blue, neuter green)",
    "German Sentence": "German example sentences, collapsed under Beispielsätze",
    "English word": "Selected meanings with their definitions",
    "English Sentence": "English example sentences, collapsed under Example sentences, one line per meaning",
    "Declension": "Collapsed noun declension table, on lines of its own",
    "Link": "Glosbe [+] link, always in the field's bottom-right corner",
    "Audio": "Pronunciation of the content before it (German or English voice); "
             "on its own, the German word. /@ before that content: sound only, no text",
    "Image": "Picture chosen in the preview; empty with No image",
}
TOKENS = list(TOKEN_HELP)
# Saved settings from before templates mapped each field to one fixed option.
LEGACY_OPTIONS = {
    "German word": "@German word @Audio\n@German Sentence\n@Declension @Link",
    "English translation": "@English word\n@English Sentence",
    "Declension": "@Declension",
    "Image": "@Image",
    "Audio": "@Audio",
    "Skip": "",
}
GENDER_COLORS = {"m": "red", "f": "blue", "n": "green"}
_ARTICLE_GENDER = {"der": "m", "die": "f", "das": "n"}
_SPOKEN = {"German word", "German Sentence", "English word", "English Sentence"}
# Collapsed sections: always lines of their own, whatever is typed around them.
_BLOCKS = {"German Sentence", "English Sentence", "Declension"}
# Tokens that began their own line before templates kept what is typed between tokens.
_OWN_LINE = {"German word", "German Sentence", "English word", "English Sentence", "Image"}
# "//" first (a written "/"), then tokens, longest names first; "@Images" is text,
# not @Image. A single "/" right before a token silences it.
_TOKEN_RE = re.compile(
    "(//)|(/?)@(" + "|".join(r"\s+".join(map(re.escape, name.split()))
                             for name in sorted(TOKENS, key=len, reverse=True)) + r")(?!\w)",
    re.IGNORECASE)


def _token_name(typed: str) -> str:
    typed = " ".join(typed.split()).casefold()
    return next(name for name in TOKENS if name.casefold() == typed)


def card_pair(result: dict) -> dict:
    german = result["german_word"]
    pos = result["german_pos"]
    gender = result.get("gender")
    if not gender and "noun" in pos.split():
        gender = _ARTICLE_GENDER.get(german.split(" ", 1)[0].casefold())
    return {
        "german": f"{german} ({pos})" if pos else german,
        "audio_text": german,
        "gender": gender,
        "headword_html": f'<b>{escape(german)}</b>' + (f' <small>({escape(pos)})</small>' if pos else ""),
        "english": result["content"],
        "english_word": result["english"],
        "english_html": result["english_html"],
        "search_html": result["html"],
        "german_examples": result["german_examples"],
        "english_examples": result["english_examples"],
        "url": result["url"],
        "declension": result["declension"],
    }


def _inline_blocks(html: str) -> str:
    """Block HTML as inline content: each <div>/<p> becomes a <span> with a <br>
    before it unless it starts its container, so what a template puts after it
    continues its last line."""
    soup = BeautifulSoup(html, "html.parser")
    for block in soup.find_all(["div", "p"]):
        previous = block.previous_sibling
        while isinstance(previous, NavigableString) and not previous.strip():
            previous = previous.previous_sibling
        if previous is not None:
            block.insert_before(soup.new_tag("br"))
        block.name = "span"
        style = re.sub(r"(?:^|;)\s*(?:margin|padding|text-align)[^;]*", "", block.get("style", "")).strip("; ")
        if style:
            block["style"] = style
        elif block.has_attr("style"):
            del block["style"]
    return str(soup)


def _collapsed(label: str, body: str) -> str:
    """A section that starts closed, as Anki shows <details>."""
    return f'<details><summary style="cursor:pointer">{label}</summary>{body}</details>'


def combine_meanings(meanings: list[dict]) -> dict:
    """One note from the checked meanings, in list order. Word content is inline
    (<span>, lines split by <br>) so separators typed in a template sit beside it;
    example sentences are collapsed sections, as before templates."""
    first = meanings[0]
    color = GENDER_COLORS.get(first["gender"] or "")
    headword_style = f' style="color:{color}"' if color else ""
    german_sentences = list(dict.fromkeys(s for meaning in meanings for s in meaning["german_examples"]))
    # A meaning's English examples share one line (no breaks between them).
    seen, english_groups = set(), []
    for meaning in meanings:
        group = [s for s in dict.fromkeys(meaning["english_examples"]) if s not in seen]
        seen.update(group)
        if group:
            english_groups.append(group)
    url = escape(first["url"], quote=True)
    return {
        "german": first["german"],
        "audio_text": first["audio_text"],
        "headword_html": f'<span lang="de"{headword_style}>{first["headword_html"]}</span>',
        "german_sentences": german_sentences,
        "german_sentences_html": (_collapsed("Beispielsätze", "".join(
            f'<p lang="de" style="margin:12px 0">{s}</p>' for s in german_sentences)) if german_sentences else ""),
        "english_words": list(dict.fromkeys(meaning["english_word"] for meaning in meanings)),
        "english_html": _inline_blocks("".join(meaning["english_html"] for meaning in meanings)),
        "english_sentences": [s for group in english_groups for s in group],
        "english_sentences_html": (_collapsed("Example sentences", "".join(
            f'<p lang="en" style="margin:6px 0">{" ".join(group)}</p>' for group in english_groups))
            if english_groups else ""),
        "declension": first["declension"],
        "link_html": (f'<div style="text-align:right"><a style="color:#0078d4" href="{url}" '
                      'title="Open in Glosbe">[+]</a></div>'),
    }


def parse_template(template: str) -> list[tuple[str, str]]:
    """("token", name), ("silent", name) for /@name, and ("text", text) for what
    is typed between them, kept as typed (spaces, commas, new lines); "//" is a
    written "/". Tokens match case-insensitively; the template's own leading and
    trailing whitespace is dropped."""
    template = template.replace("\r\n", "\n").strip()
    parts, text, pos = [], "", 0
    for match in _TOKEN_RE.finditer(template):
        text += template[pos:match.start()]
        pos = match.end()
        if match.group(1):
            text += "/"
            continue
        if text:
            parts.append(("text", text))
            text = ""
        parts.append(("silent" if match.group(2) else "token", _token_name(match.group(3))))
    text += template[pos:]
    if text:
        parts.append(("text", text))
    return parts


def upgrade_template(template: str) -> str:
    """A template saved when each content token began its own line, with those
    line breaks written in, so the field keeps its look now that what is typed
    between tokens is kept as typed."""
    template = template.replace("\r\n", "\n").strip()
    out, pos = "", 0
    for match in _TOKEN_RE.finditer(template):
        if match.group(1) or _token_name(match.group(3)) not in _OWN_LINE or not template[:match.start()].strip():
            continue
        out += template[pos:match.start()].rstrip() + "\n"
        pos = match.start()
    return out + template[pos:]


def _plain(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", "", re.sub(r"(?i)<br\s*/?>", " ", html))).split())


def speech(card: dict, token: str) -> tuple[str, str]:
    """(language, text) that @Audio speaks for `token`."""
    if token == "German Sentence":
        return "de", " ".join(_plain(s) for s in card["german_sentences"])
    if token == "English word":
        return "en", ", ".join(card["english_words"])
    if token == "English Sentence":
        return "en", " ".join(_plain(s) for s in card["english_sentences"])
    # Singular and plural, read naturally rather than the separator.
    return "de", card["audio_text"].replace(" | ", ", ")


def _spoken_tokens(parts: list[tuple[str, str]]):
    """(kind, token) for each @Audio: it speaks the closest text token before it,
    shown or /@ silent, skipping @Audio, @Image, @Declension and @Link; with none
    before it, the German word."""
    previous = None
    for kind, value in parts:
        if kind != "text" and value in _SPOKEN:
            previous = value
        elif kind != "text" and value == "Audio":
            yield kind, previous or "German word"


def field_audio(template: str, card: dict) -> list[tuple[str, str]]:
    """(language, text) of every clip the template needs, in order."""
    requests = (speech(card, token) for kind, token in _spoken_tokens(parse_template(template))
                if kind == "token")
    return [request for request in requests if request[1]]


def audio_filename(language: str, text: str) -> str:
    """google-{sha1 in five groups}.mp3 (HyperTTS style). German hashes the text
    alone, as before, so earlier files are reused; other languages add theirs."""
    digest = hashlib.sha1((text if language == "de" else f"{language}:{text}").encode()).hexdigest()
    return "google-" + "-".join(digest[i:i + 8] for i in range(0, 40, 8)) + ".mp3"


def render_field(template: str, card: dict, image: str = "", sounds: dict | None = None) -> str:
    """A field's HTML for the preview and Anki. `image` is the chosen picture's
    <img> or ""; `sounds` maps (language, text) to a clip's file name. Black and
    centred; the headword carries its gender colour; @Link sits bottom-right;
    typed text stays where it was typed, a new line as <br>."""
    sounds = sounds or {}
    parts = parse_template(template)
    spoken = iter(_spoken_tokens(parts))
    content = {
        "German word": card["headword_html"],
        "German Sentence": card["german_sentences_html"],
        "English word": card["english_html"],
        "English Sentence": card["english_sentences_html"],
        "Declension": card["declension"],
        "Image": image,
    }
    items, link = [], False   # [kind, value]: "text" as typed, else "inline"/"block" HTML
    for kind, value in parts:
        if kind == "text":
            items.append(["text", value])
        elif value == "Audio":
            name = sounds.get(speech(card, next(spoken)[1]))
            if kind == "token" and name:
                items.append(["inline", f"[sound:{name}]"])
        elif kind == "silent":
            continue   # only what a following @Audio speaks
        elif value == "Link":
            link = True
        elif content[value]:
            items.append(["block" if value in _BLOCKS else "inline", content[value]])
    if link:   # always the bottom-right corner
        items.append(["block", card["link_html"]])
    pieces = []
    for index, (kind, value) in enumerate(items):
        if kind == "text":
            # A block starts its own line: a new line or space beside it would only add an empty line.
            if index == 0 or items[index - 1][0] == "block":
                value = value.lstrip()
            if index + 1 == len(items) or items[index + 1][0] == "block":
                value = value.rstrip()
            value = escape(value).replace("\n", "<br>")
        pieces.append(value)
    body = "".join(pieces)
    return f'<div style="text-align:center;color:black">{body}</div>' if body else ""


def _field_tags(side: str) -> list[str]:
    """Case-folded names of the fields a template side displays, in order
    ({{#F}}, {{^F}} and {{/F}} only test a field)."""
    names = []
    for tag in re.findall(r"{{(.*?)}}", side, re.S):
        tag = tag.strip()
        if tag and tag[0] not in "#^/!":
            names.append(tag.rsplit(":", 1)[-1].strip().casefold())
    return list(dict.fromkeys(names))


def shown_fields(card_templates: dict) -> set[str]:
    """Case-folded names of the fields Anki's card templates display."""
    return {name for sides in card_templates.values() for side in sides.values() for name in _field_tags(side)}


def card_sides(card_templates: dict) -> tuple[list[str], list[str]]:
    """Case-folded fields the first card shows on its front, then those its back
    adds, in template order: the order the preview lays the card out in."""
    if not card_templates:
        return [], []
    sides = next(iter(card_templates.values()))
    front = [name for name in _field_tags(sides.get("Front", "")) if name != "frontside"]
    back = [name for name in _field_tags(sides.get("Back", "")) if name != "frontside" and name not in front]
    return front, back
