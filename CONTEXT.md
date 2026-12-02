# Glosbe → Anki — Project Context

PyQt6 desktop app: search German words on Glosbe, select meanings, edit a preview,
optionally choose an image, generate German pronunciation with gTTS, then add
**one Anki note containing all selected meanings** through AnkiConnect.
No dict.cc requests or dependencies remain.

## Start here for future changes

1. Read this file, then the module owning the requested behavior; do not rebuild
   the former monolithic `dict_anki.py`.
2. Run offline checks before/after edits. Use existing venv; add no test framework.
3. Keep generated HTML separate from Qt's display-only HTML. Never submit
   `HtmlView.toHtml()` directly: it contains temporary collapse markers and omits
   hidden sections. Popup field source is the Anki payload authority.
4. Launch real GUI when changing UI behavior. Exercise copying, editing,
   Ctrl+Z/redo, collapse toggles, audio arrival and resize. Inspect screenshots.
5. Do not create/delete real Anki notes for tests. Use mocks or read-only
   `canAddNotes`. Do not rebuild/install unless requested; source edits do not
   update an already-built executable.

## Modules

| File | Responsibility |
|---|---|
| `app.py` | Main search window, selection, fuzzy filter/copy, field mapping, icon, entry point |
| `glosbe.py` | Glosbe dictionary/grammar requests, parsing, noun forms, image metadata |
| `cards.py` | Qt-free card assembly, collapsed examples, field mapping descriptions |
| `integrations.py` | AnkiConnect, config persistence, gTTS |
| `preview.py` | Editable popup, optional image picker, thumbnail/audio workers, media/note submission |
| `widgets.py` | Shared Qt widgets, editable HTML view, collapse toggles, HTML/text helpers |
| `test_glosbe.py` | Offline assert-based regression checks; HTTP/Anki writes mocked |
| `install.py` | PyInstaller build and Linux/Windows desktop registration |

`dict_anki.py` was replaced by these focused modules. Existing config/media,
executable, icon and desktop-entry identifiers remain stable for compatibility.

## Run, test, build

Requires Python 3.10+, internet access, Anki running with **AnkiConnect**
(add-on `2055492159`). Dependencies: `requirements.txt`.

```bash
python -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/python app.py

# Offline checks: no real Anki notes created.
QT_QPA_PLATFORM=offscreen venv/bin/python test_glosbe.py

# Build executable and install desktop integration on target OS.
python install.py
```

Windows uses `venv\Scripts\python.exe` instead of `venv/bin/python`.

- Installer uses `$PYTHON`, otherwise project venv, otherwise current Python;
  installs missing requirements and PyInstaller.
- PyInstaller produces `dist/dict-anki` or `dist\dict-anki.exe` with
  `--onefile --windowed`. Rebuild after source changes. Cross-compiling unsupported.
- Linux desktop entry: `~/.local/share/applications/dict-anki.desktop`, pointing
  to `dist/dict-anki`. Windows shortcuts: **Glosbe → Anki**, Desktop/Start Menu.
- Windows shortcuts are saved under an ASCII temporary name, then moved into
  place because WScript.Shell can corrupt `→` in paths.

## Dictionary — `glosbe.py`

`fetch_search(word)` requests `https://glosbe.com/de/en/{encoded_word}`:

```python
{
    "results": [{
        "german_word": "der Eingang | die Eingänge",
        "german_pos": "noun",
        "english": "entrance",
        "content": "...",           # Plain bilingual text for copy/filter
        "html": "...",              # Bilingual search-row HTML
        "english_html": "...",      # English heading + definitions only
        "german_examples": ["..."],  # Sanitized inline HTML
        "english_examples": ["..."],
        "url": "https://glosbe.com/de/en/Eingang",
        "declension": "...",        # Native collapsed <details> table, or ""
    }],
    "images": [{"id": "332082", "description": "entrance", "url": "https://glosbe.com/..."}],
    "warning": "",
}
```

- Only first **German-English dictionary** section is used. Alternative spellings,
  automatic translations, less-frequent lists and translation memory excluded.
  Expanded meaning fragments are not fetched.
- Preserve meaning headings, parts of speech, definitions, emphasis and paired
  examples. Omit source labels such as `en.wiktionary.org` and `[..]` markers.
- External markup is rebuilt from allowed emphasis tags. Do not import provider
  scripts, event handlers, arbitrary attributes or remote resources.
- Headword, part of speech and gender come from `.phrase__translation__summary`.
  Nouns fetch its same-origin HTTPS `data-fragment-url`. First noun declension
  table's nominative definite-article/noun columns supply singular/plural forms.
  Never infer plural spelling. Grammar request failures retain meanings and show
  a warning; unavailable forms are not guessed.
- Images come from `[data-testid="translation-images"]`: numeric IDs, HTTPS
  `glosbe.com` URLs only. No dict.cc/Shutterstock fallback, no warm-up request.
- Blank query or HTTP 404 returns empty results/images. Other dictionary HTTP
  errors reach the UI.

## Main search window — `app.py`

- Live search: at least two characters, 600 ms debounce. Search runs in QThread.
- Each unchecked rich-text row represents one complete meaning. Native checkboxes
  remain usable through `_MeaningDelegate`. Section headers carry no UserRole data.
- German heading includes article/plural when known and part of speech.
  **No noun declension table in main window**; table belongs in preview popup.
- Ctrl+F shows fuzzy filter; matching rows move first, others dim. Escape restores
  original order. Rows move without rebuilding, preserving check states.
  Matching ignores case/accents/ß, supports substring, in-order letters and typos.
- Ctrl+C copies checked rows in current order, otherwise current row. Right-click:
  **Copy checked**, **Copy this row**. Copy retains complete bilingual block.
- All content text is copyable: search rows, German heading, actual field names,
  mapping samples, popup title/content, image captions and audio filename.
  `ContentLabel` supports mouse/keyboard selection; deck/note selections use
  `CopyableComboBox` (read-only line edit, selectable/copyable value).
  Static buttons, section titles, status messages and instructions are system UI
  text, not content-copy targets. Mapping options remain normal selection controls.
- Deck, note type and field names load from AnkiConnect. Mapping descriptions,
  tooltips and selected-content samples identify what each actual Anki field gets.
  Config saves when popup opens.

## Card assembly and mappings — `cards.py`

`card_pair` prepares each search row. `combine_meanings` joins checked meanings in
current list order into one note:

| Mapping | Field content |
|---|---|
| German word | Centered headword, article/plural, part of speech, pronunciation, collapsed German examples, collapsed noun declension; bottom-right `[+]` Glosbe link |
| English translation | Centered meaning + part of speech + definitions, collapsed English examples per meaning; meanings remain vertically ordered, no divider lines or extra blank gaps |
| Declension | Optional additional field containing collapsed noun declension; German side still includes table |
| Image | Selected Glosbe thumbnail reference, or empty if **No image** |
| Audio | Pronunciation sound tag only |
| Skip | Omitted from note payload |

German examples are deduplicated. German/English examples and noun declension
start collapsed via native `<details><summary>`. English example sentences within
each meaning share one zero-margin paragraph, joined by spaces; do not add `<br>`,
`<hr>` or separate paragraph breaks between those sentences. English meaning
headings/definitions have zero padding/margins; search rows keep bilingual layout.
Sources are not included.
TTS speaks only headword's singular/plural, not examples, part of speech or links.
Anki note templates determine actual generated cards; one note may yield multiple
cards depending on chosen note type.

## Preview popup — `preview.py`, `widgets.py`

- Each mapped field shows actual Anki field name and mapping label.
- German/English/Declension fields have **Edit / Preview** and **HTML** tabs.
  Rendered text is directly editable; expand examples/declension before editing
  them. HTML tab edits full source, including hidden content. Changes sync both
  ways and are used in final note. Other fields use editable line edits.
- Qt does not support native `<details>`. `HtmlView` renders independent indexed
  toggle links, retains original hidden HTML and recovers edited sections through
  named anchors. Preview-only toggle markers never enter Anki payload.
- Never call `setHtml` during resize: Qt layout re-entry previously duplicated
  entire documents. Render only for changed content or explicit toggles.
- `setHtml()` clears Qt undo history. `HtmlView` therefore records canonical HTML
  snapshots; Ctrl+Z, Ctrl+Shift+Z/Ctrl+Y and right-click Undo/Redo restore those
  snapshots, including hidden content. Toggles are presentation state, not edits.
  `set_content(record=True)` records source edits; initial/programmatic content
  loads reset history. Synchronization uses QTextCursor replacements, not
  `QPlainTextEdit.setPlainText()`, so HTML-tab native undo remains usable.
- Named `section-end:N` anchors sit at the end of each existing section block,
  never in extra paragraphs; pronunciation uses a named anchor plus invisible
  character. Remove display markers when reconstructing canonical HTML.
  Preserve these boundaries when changing rich editing or compact spacing.
- User-edited fields are dirty and not overwritten by arriving audio/thumbnails.
  Sound-tag synchronization changes only audio references. Choosing a thumbnail
  or **No image** explicitly replaces mapped Image field content.
- Optional image picker starts on **No image**; no thumbnail auto-selected.
  Select a thumbnail to include it; choose **No image** again to remove it.
  No image media is stored when none selected. Right-click loaded thumbnail:
  **Copy**. Images and TTS load in separate QThreads.
- Outer content scroll and fixed-height thumbnail strip are separate widgets;
  dialog height must never stretch thumbnail area. Add/Cancel stay outside scroll.
- Audio auto-plays when ready. German field embeds `[sound:google-….mp3]`.
  Filename = SHA-1 of spoken text split into five eight-character groups:
  `google-{8}-{8}-{8}-{8}-{8}.mp3` (HyperTTS convention).
- **Regenerate** uses current German field's first text line, excluding HTML,
  part of speech and existing sound tags. Add disabled during regeneration.
- `[+]` opens matching HTTPS Glosbe page through OS browser. Other URL schemes
  and hosts are not opened by preview link handler.
- Closing popup stops/joins workers and releases temporary audio file.

## Anki and settings — `integrations.py`

- `anki(action, **params)` posts AnkiConnect v6 JSON to `http://localhost:8765`,
  checks HTTP status, raises on returned API errors.
- Add stores selected image (`dict_anki_glosbe_img_{id}.jpg`) and generated audio
  through `storeMediaFile`, then submits one `addNote`, tag `glosbe`, duplicates
  disallowed. No image selected means empty Image field, no image upload.
- `note.fields` receives edited/generated HTML verbatim, never double-escaped.
  Collapse toggles and rendered editing must preserve hidden example/table content.
- Config: `~/.dict_anki.json`, last deck/model and per-model field mappings.
  Keep legacy filename so existing user settings continue loading.
- All pronunciation comes from gTTS, German language. Replace ` | ` with `, `
  when speaking singular/plural.

## Regression checks and verification boundaries

`test_glosbe.py` covers parser/URL handling, sanitized HTML, noun forms, grammar
request failure, selection/filter/copy, mappings, combined notes, collapse toggles,
HTML/rich-text edit synchronization, hidden-content preservation, optional image
selection/removal, repeated-resize duplication, audio tags, content copying,
Ctrl+Z/redo across toggles/tab changes/media updates, compact English formatting
and mocked Anki payloads.
Tests must not create notes in user's live collection.

Live GUI checks use real search, popup editing/toggles and loaded thumbnails;
inspect screenshots, not only imports. AnkiConnect `canAddNotes` validates payload
acceptance without creating a note; it does not prove final template rendering.

## Icons and compatibility

- `_render_icon_pixmap()` draws ♾ on dark rounded square. Render icons with native
  Qt platform plugin; headless/offscreen font rendering may produce an empty box.
- Startup writes icon to `~/.local/share/icons/hicolor/256x256/apps/dict-anki.png`.
- `setApplicationName("dict-anki")` matches desktop `StartupWMClass=dict-anki`.
- Legacy `dict-anki` / `dict_anki` config/media/desktop identifiers are compatibility
  names only. Dictionary, grammar and image requests use Glosbe; audio uses gTTS.
