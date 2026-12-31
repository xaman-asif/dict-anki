"""Glosbe German-English dictionary, grammar, and image extraction."""
import re
from html import escape
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString

GLOSBE_URL = "https://glosbe.com/de/en/"
GENDER_ARTICLE = {"m": "der", "f": "die", "n": "das"}
_session: requests.Session | None = None


def _get_session() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9,de;q=0.8",
            "Referer": GLOSBE_URL,
        })
    return _session


def fetch_search(word: str) -> dict:
    """Fetch Glosbe's German-English dictionary; each result is one whole meaning."""
    word = word.strip()
    if not word:
        return {"results": [], "images": []}
    r = _get_session().get(GLOSBE_URL + quote(word, safe=""), timeout=10)
    if r.status_code == 404:
        return {"results": [], "images": []}
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    results = _parse_results(soup, word)
    warning = ""
    summary = soup.select_one(".phrase__translation__summary")
    fragment = summary.get("data-fragment-url", "") if summary else ""
    if results and "noun" in results[0]["german_pos"].split() and fragment:
        url = urljoin(GLOSBE_URL, fragment)
        parsed = urlparse(url)
        if parsed.netloc != "glosbe.com" or parsed.scheme != "https":
            raise ValueError("Invalid Glosbe grammar URL")
        try:
            r = _get_session().get(url, timeout=10)
            r.raise_for_status()
            noun, declension = _parse_declension(BeautifulSoup(r.text, "html.parser"))
            for result in results:
                result["german_word"] = noun or result["german_word"]
                result["declension"] = declension
        except requests.RequestException as exc:
            warning = f"Grammar unavailable; plural not fetched: {exc}"
    return {"results": results, "images": _extract_images(soup), "warning": warning}


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.get_text()).strip() if node else ""


def _inline_html(node) -> str:
    """Keep emphasis only; never import scripts, attributes, or remote resources."""
    if isinstance(node, NavigableString):
        return escape(re.sub(r"\s+", " ", str(node)))
    if node.name in ("script", "style", "iframe", "object"):
        return ""
    content = "".join(_inline_html(child) for child in node.children)
    if node.name == "br":
        return "<br>"
    return f"<{node.name}>{content}</{node.name}>" if node.name in ("b", "strong", "i", "em", "sup", "sub") else content


def _parse_results(soup: BeautifulSoup, word: str) -> list[dict]:
    heading = soup.find("h2", string=re.compile(r"^\s*German-English dictionary\s*$"))
    if heading is None:
        return []
    dictionary = heading.parent.parent
    section = heading.find_parent("section")
    summary = section.select_one(".phrase__translation__summary") if section else None
    headword = summary.select_one("[data-fragment-close-on-click]") if summary else None
    grammar = [_text(s) for s in summary.select("span.text-xxs > span")] if summary else []
    gender = next((g for label, g in (("masculine", "m"), ("feminine", "f"), ("neuter", "n"))
                   if label in grammar), None)
    german = format_german(_text(headword) or word, gender)
    german_pos = " ".join(g for g in grammar if g not in ("masculine", "feminine", "neuter"))

    results = []
    # ponytail: initial meaning blocks only; fetch translation fragments for expanded senses.
    for row in dictionary.select('[data-element="translation"]'):
        title = row.select_one("h3")
        english = _text(title)
        if not english:
            continue
        part_of_speech = " ".join(_text(s) for s in title.parent.select("span > span"))
        lines = [f"{english} {part_of_speech}".strip()]
        heading_html = (f'<div style="font-size:1.15em;margin-bottom:6px"><b>{escape(english)}</b>'
                        f' <small>{escape(part_of_speech)}</small></div>')
        html = ['<div lang="en" style="text-align:left;padding:8px 0">', heading_html]
        english_html = ['<div lang="en" style="text-align:center;margin:0;padding:0">',
                        heading_html.replace('margin-bottom:6px', 'margin:0')]
        examples = {"de": [], "en": []}
        for definition in row.select(".translation__definition"):
            for marker in definition.find_all(string=re.compile(r"\[\.{2,}\]\s*$")):
                marker.replace_with(re.sub(r"\s*\[\.{2,}\]\s*$", "", str(marker)))
            lines.append(_text(definition))
            definition_html = f'<p style="margin:4px 0">{_inline_html(definition).strip()}</p>'
            html.append(definition_html)
            english_html.append(definition_html.replace('margin:4px 0', 'margin:0'))
        for example in row.select(".translation__example"):
            paragraphs = example.select("p")
            lines.extend(_text(p) for p in paragraphs)
            for lang, paragraph in zip(("de", "en"), paragraphs):
                examples[lang].append(_inline_html(paragraph).strip())
            # The translation goes below its sentence, not beside it (user request).
            rows = "".join(f'<tr><td lang="{lang}" style="padding:{padding}">{_inline_html(p).strip()}</td></tr>'
                           for lang, padding, p in zip(("de", "en"), ("6px 10px 1px", "1px 10px 6px"), paragraphs))
            html.append(f'<table style="width:100%;border-left:2px solid #888;margin:8px 0">{rows}</table>')
        html.append("</div>")
        english_html.append("</div>")
        results.append({
            "german_word": german,
            "german_pos": german_pos,
            "english": english,
            "content": "\n".join(line for line in lines if line),
            "html": "".join(html),
            "english_html": "".join(english_html),
            "german_examples": examples["de"],
            "english_examples": examples["en"],
            "url": GLOSBE_URL + quote(_text(headword) or word, safe=""),
            "declension": "",
            "gender": gender,
        })
    return results


def _parse_declension(soup: BeautifulSoup) -> tuple[str, str]:
    for table in soup.select(".grammar-tables table"):
        rows = table.select("tr")
        if len(rows) < 3:
            continue
        groups = [_text(cell).casefold() for cell in rows[0].find_all(["th", "td"], recursive=False)]
        labels = [_text(cell).casefold() for cell in rows[1].find_all(["th", "td"], recursive=False)]
        nominative = next((row for row in rows[2:] if _text(row.find("th")).casefold() == "nominative"), None)
        if not {"singular", "plural"}.intersection(groups) or "noun" not in labels or nominative is None:
            continue
        cells = nominative.find_all(["th", "td"], recursive=False)
        if len(cells) != len(labels):
            continue
        # Glosbe orders singular before plural; noun columns follow their definite article.
        nouns = [i for i, label in enumerate(labels) if label == "noun"]
        forms = [f"{_text(cells[i - 1])} {_text(cells[i])}".strip() for i in nouns
                 if i > 0 and _text(cells[i]) not in ("", "—", "–", "-")]
        rendered = []
        for row in rows:
            columns = []
            for cell in row.find_all(["th", "td"], recursive=False):
                span = cell.get("colspan", "1")
                span = span if span.isdigit() and 1 <= int(span) <= 12 else "1"
                columns.append(f'<{cell.name} colspan="{span}" '
                               f'style="border:1px solid #888;padding:5px;text-align:center">'
                               f'{_inline_html(cell).strip()}</{cell.name}>')
            rendered.append("<tr>" + "".join(columns) + "</tr>")
        # Centred like the rest of the card: text-align does not move a table, so
        # align="center" (Qt's preview) and auto margins (Anki) centre it.
        html = ('<details><summary style="cursor:pointer">Noun declension</summary>'
                '<table align="center" style="border-collapse:collapse;margin:8px auto 0;font-size:0.9em">'
                + "".join(rendered) + "</table></details>")
        return " | ".join(forms), html
    return "", ""


def _extract_images(soup: BeautifulSoup) -> list[dict]:
    """Only dictionary images, not logos or avatars elsewhere on the page."""
    images = []
    for button in soup.select('[data-testid="translation-images"] [data-image-id]'):
        image = button.select_one("img[src]")
        image_id = button.get("data-image-id", "")
        if image is None or not image_id.isdigit():
            continue
        url = urljoin(GLOSBE_URL, image["src"])
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "glosbe.com":
            continue
        images.append({
            "id": image_id,
            "description": button.get("data-caption") or image.get("alt", ""),
            "url": url,
        })
    return images


def format_german(word: str, gender: str | None) -> str:
    article = GENDER_ARTICLE.get(gender or "")
    if gender == "pl":
        return f"die {word}"
    return f"{article} {word}" if article else word
