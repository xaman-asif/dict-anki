"""Card content and field mappings, independent of Qt and network services."""
from html import escape

FIELD_HELP = {
    "German word": "Centered headword, plural, pronunciation, collapsed German examples and noun declension, Glosbe link",
    "English translation": "Selected meanings stacked vertically with definitions and collapsed English examples",
    "Declension": "Collapsed noun declension only (optional extra field; also included on German side)",
    "Image": "Optional Glosbe image; empty until a thumbnail is selected",
    "Audio": "Pronunciation audio only",
    "Skip": "Leave this Anki field empty",
}
FIELD_OPTIONS = list(FIELD_HELP)
HTML_FIELDS = {"German word", "English translation", "Declension"}


def example_sentences(sentences: list[str], language: str) -> str:
    if not sentences:
        return ""
    label = "Beispielsätze" if language == "de" else "Example sentences"
    unique = dict.fromkeys(sentences)
    if language == "en":
        paragraphs = f'<p lang="en" style="margin:0">{" ".join(unique)}</p>'
    else:
        paragraphs = "".join(f'<p lang="de" style="margin:12px 0">{sentence}</p>' for sentence in unique)
    return f'<details><summary style="cursor:pointer">{label}</summary>{paragraphs}</details>'


def card_pair(result: dict) -> dict:
    german = result["german_word"]
    pos = result["german_pos"]
    return {
        "german": f"{german} ({pos})" if pos else german,
        "audio_text": german,
        "headword_html": f'<b>{escape(german)}</b>' + (f' <small>({escape(pos)})</small>' if pos else ""),
        "english": result["content"],
        "english_html": result["english_html"],
        "search_html": result["html"],
        "german_examples": result["german_examples"],
        "english_examples": result["english_examples"],
        "url": result["url"],
        "declension": result["declension"],
    }


def combine_meanings(meanings: list[dict]) -> dict:
    first = meanings[0]
    sentences = example_sentences([sentence for meaning in meanings for sentence in meaning["german_examples"]], "de")
    url = escape(first["url"], quote=True)
    german_html = ('<div lang="de" style="text-align:center">'
                   f'<div>{first["headword_html"]}</div><!-- pronunciation -->{sentences}<!-- declension -->'
                   f'<div style="text-align:right"><a style="color:#0078d4" href="{url}" title="Open in Glosbe">[+]</a></div></div>')
    english_html = "".join(
        meaning["english_html"] + example_sentences(meaning["english_examples"], "en")
        for meaning in meanings)
    return {
        "german": first["german"],
        "audio_text": first["audio_text"],
        "german_html": german_html,
        "english_html": english_html,
        "declension": first["declension"],
    }
