# Glosbe → Anki — Project Context

PyQt6 desktop app: search German words on Glosbe, select meanings, choose what
each Anki field gets with **@token templates**, check the HTML preview, optionally
choose an image, generate German/English pronunciation in the voice chosen for
each kind of content (Google, Microsoft Edge or offline Piper), then add **one
Anki note containing all selected meanings** through AnkiConnect. **Insert**
makes a note from text typed in a form instead.
No dict.cc requests or dependencies remain.

## Start here for future changes

1. Read this file, then the module owning the requested behavior; do not rebuild
   the former monolithic `dict_anki.py`.
2. Run offline checks before/after edits. Use existing venv; add no test framework.
3. Field HTML starts from `cards.render_field()`; the preview shows it, the user
   may edit it there (Edit / Preview or HTML tab), and Add sends what each
   `FieldView.html()` holds (**the card is inserted exactly as previewed**). Never
   submit `FieldView.toHtml()`: it holds display-only collapse links, 🔊 links and
   markers and omits collapsed sections; `html()` is the recovered field HTML.
4. Launch real GUI when changing UI behavior. Exercise copying, text selection,
   result checkbox clicks/Space, typing @ in Field Mapping, collapse toggles,
   choosing a picture, audio arrival and resize. Inspect screenshots. Check
   Windows as well as Linux: localhost resolution, code-page file encoding and
   window sizing differ there. Anki renders cards with Chromium: Edge/Chrome
   headless on a page built from the note type's templates + CSS
   (`modelTemplates`/`modelStyling`, read-only) shows the real card layout.
5. Do not create/delete real Anki notes for tests. Use mocks or read-only
   `canAddNotes`. Do not rebuild/install unless requested; source edits do not
   update an already-built executable. Live checks must not write the user's
   config (patch `app.save_config` and `preview.save_config`, or pass a copy) or
   play sound (patch `QMediaPlayer.play`), and must not set the system clipboard
   (offscreen tests have a clipboard of their own; live ones would replace the
   user's): test the Insert form's paste offscreen (or call
   `insertFromMimeData` with a `QMimeData`), open files live. Patch
   `rich_text.requests.get` where a paste could download a picture.
6. Working-tree files are CRLF on Windows (Git stores LF). Keep them CRLF: Git
   Bash `sed -i` and some editors write LF.

## Modules

| File | Responsibility |
|---|---|
| `app.py` | Main search window, selection, fuzzy filter/copy, field templates, icon, entry point |
| `glosbe.py` | Glosbe dictionary/grammar requests, parsing, noun forms and gender, image metadata |
| `cards.py` | Qt-free card assembly, @token templates → field HTML, gender colours, audio requests and clip names |
| `integrations.py` | AnkiConnect, config persistence |
| `tts.py` | Qt-free text-to-speech: voice catalogue, speeds, Google/Edge/Piper synthesis, Piper voice downloads |
| `voice_settings.py` | `AudioWorker` (clips in a QThread) and the preview's voice **Settings** dialog |
| `insert_form.py` | **Insert** form: an input per @variable of the Field Mapping, each with a Rich text switch (on by default); @Image one rich line of picture chips |
| `rich_text.py` | The Insert form's rich text editor on `QTextEdit`: paste keeping source formatting, pictures (media), card HTML export |
| `preview.py` | Preview popup (a row per field: Edit / Preview and HTML tabs), optional image picker, thumbnail/audio workers, voice settings, media/note submission |
| `widgets.py` | Shared Qt widgets: `TemplateEdit` (multi-line template box, @ list), `FieldView` (a field's editable rendered HTML), labels, HTML/text helpers |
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

# Offline checks: no real Anki notes created. The script defaults
# QT_QPA_PLATFORM to offscreen, so `python test_glosbe.py` works on Windows too.
QT_QPA_PLATFORM=offscreen venv/bin/python test_glosbe.py

# Build executable and install desktop integration on target OS.
python install.py
```

Windows uses `venv\Scripts\python.exe` instead of `venv/bin/python`.

- Installer uses `$PYTHON`, otherwise project venv, otherwise current Python;
  installs missing requirements and PyInstaller.
- PyInstaller produces `dist/dict-anki` or `dist\dict-anki.exe` with
  `--onefile --windowed`. Rebuild after source changes. Cross-compiling unsupported.
- PyInstaller leaves package data out: `install.py` adds Piper's
  `piper_tts/espeak-ng-data` (its phoneme data) with `--add-data`, and only
  that folder (the package's Hebrew/Arabic/Lithuanian data isn't needed).
  onnxruntime and numpy (Piper) make the executable larger.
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
        "gender": "m",              # "m"/"f"/"n" from the summary, or None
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
- The declension table is centred like the rest of the card: `align="center"`
  (Qt) plus `margin:8px auto 0` (Chromium/Anki) on the table, `text-align:center`
  on cells. `text-align` alone never moves a table.
- Images come from `[data-testid="translation-images"]`: numeric IDs, HTTPS
  `glosbe.com` URLs only. No dict.cc/Shutterstock fallback, no warm-up request.
- Blank query or HTTP 404 returns empty results/images. Other dictionary HTTP
  errors reach the UI.

## Main search window — `app.py`

- Live search: at least two characters, 600 ms debounce. Search runs in QThread.
- Each unchecked rich-text row represents one complete meaning. Section headers
  carry no UserRole data. Each meaning row's text area is a `_SelectableMeaning`
  label opened as a persistent editor by `_MeaningDelegate`; the native checkbox
  beside it stays uncovered. Qt treats rows with editors specially, so
  `_ResultsList.edit()` runs the delegate's checkbox handling first (click, Space)
  and never moves focus into labels, and the delegate ignores label focus-out
  (otherwise Qt drops the next click on that row). Moving/clearing rows closes
  labels; `_open_row_labels()` reopens them. `paint()` draws text only without one.
- German heading includes article/plural when known and part of speech.
  **No noun declension table in main window**; table belongs in preview popup.
- Ctrl+F shows fuzzy filter; matching rows move first, others dim. Escape restores
  original order. Rows move without rebuilding, preserving check states.
  Matching ignores case/accents/ß, supports substring, in-order letters and typos.
- Ctrl+C copies checked rows in current order, otherwise current row. Right-click:
  **Copy checked**, **Copy this row**. Copy retains complete bilingual block.
  With text selected in a row, Ctrl+C and the menu's first item **Copy** copy that
  selection with its emphasis (bold, italic) but not the dark theme's colours.
  Double-click selects the whole line (user request): the heading, definition or
  one example sentence, German or English, however it wraps.
- An example's English translation is below its German sentence, not beside it
  (user request).
- **Never let Qt's own clipboard HTML out.** It wraps even one word in `<p>`,
  which Anki pastes as a `<div>`; AwesomeTTS reads that as a line break and puts
  it in the sound file's name. Labels (`widgets.CopyLabel`) use
  `rich_text.emphasis_mime()`: only `<b>`, `<i>`… (user request: an example's
  bold word stays bold), a line per paragraph or table cell;
  the preview and the Insert editors use `rich_text.clipboard_mime()`: inline
  HTML, `<br>` only between lines, without the preview's U+200B and 🔊 markers.
  Private formats (`_VIEW_FORMAT`, `_OWN_FORMAT`) keep links, sounds and
  paragraphs for pasting inside the app.
- **Selectable text is limited, by user request, to the result rows, the
  headword label below the search bar** (`ContentLabel`) **and the preview's
  field tabs** (selectable and editable, by later request). Do not make other
  labels, field names, popup titles/captions or combos selectable. Deck/note type
  selectors are plain non-editable `QComboBox`es: an editable combo opens no list
  when its text is clicked, and `setCurrentText()` on it does not change the
  current item.
- Deck and note type names load from AnkiConnect in `AnkiLoader` (QThread) after
  the window is shown; field names and card templates load on note type change,
  with failures shown in the status bar.
- Field Mapping: one `TemplateEdit` per Anki field holding an @token template
  (see below); empty = skip the field. It is a `QPlainTextEdit` (Enter starts a
  new line, by user request) that grows with its lines and reports that height as
  its minimum; Tab still moves focus. Typing `@` opens a `QCompleter` list of all
  tokens (contains-match, so `@sent` finds both sentence tokens); while it is
  open, Enter, Tab or a click inserts the token at the cursor as one undo step
  (`keyPressEvent` leaves those keys to the completer). The popup paints rows
  with a `QItemDelegate`, so its colours come from `selection-*` palette
  properties, not `::item` rules.
- Each template's sample (that field's text for the checked or first meaning;
  `<details>` as their summary, sounds as 🔊) shows **on hover** as its tooltip,
  by user request, with a short @, separator, /@ and // hint; there is no sample
  column. `MainWindow._samples` keeps it as one line for tests. A field no card
  template displays (`shown_fields()` of `modelTemplates`; `{{#F}}` only tests)
  gets a ⚠ line in that tooltip, an amber field name with the warning on hover,
  and a "not shown on any card" note in the preview.
  Goethe Vocab List's templates never show `{{picture}}`: use `@Image` in a
  field the cards show (e.g. en_note).
- Field Mapping sits in a `FitScrollArea`: it prefers its full height, keeps at
  least two rows, and scrolls instead of squeezing the rows. A field is as tall
  as its template's lines. Only a minimum width is set on the window: an
  explicit minimum height overrides the layout minimum and let a short window
  crush the rows. Initial
  height is 85% of the available screen (max 960 px), since Qt otherwise caps it
  at 2/3 of the screen.
- Preview with every template empty shows a status hint, not an empty popup.
  Config saves when popup opens. The note type's card templates (read on model
  change) go to the popup for its row order; `{}` if AnkiConnect couldn't give them.
- **Insert** (left of Preview, by user request; enabled once a deck is listed)
  opens the Insert form below for a card typed by hand. `_preview_setup()`
  (templates, empty-mapping hint, config save) and `_show_preview()` (the popup)
  serve both buttons.

## Insert form — `insert_form.py`

- By user request: an input for each @variable the Field Mapping's templates
  use (`cards.tokens_used()`: shown or `/@`, in order of first use), built when
  the form opens. German word and Link are one line; sentences, English word and
  Declension take a line per item. **@Audio has no row** (user request: no
  label, no description): it speaks the variable before it, as always, in the
  voice and speed saved in Settings.
- **Rich text switch** (user request) under each text input's name, all but
  Link, **on by default** (user request; Ctrl+Shift+V still pastes plain): the
  input is a rich text editor (`TextInput.rich`, a `rich_text.RichTextEdit`);
  off, it is a plain text editor. Per input and per form, not saved. Switching
  keeps the text: off drops formatting and pictures, which come back if
  switched on again with the text unchanged. The German word and English word
  start bold (their plain look).
- **One format bar, above the input being typed in** (user request: not above
  every field): Bold, Italic, Underline, Strikethrough, text colour, highlight,
  🖼 picture from a file, clear formatting; Ctrl+B/I/U. `TextInput._on_focus`
  (on `QApplication.focusChanged`) shows it while that input's rich editor has
  focus; focus elsewhere in the form (another input, Link) hides it, focus
  outside the inputs (Preview, another window) leaves it as it is. The rows
  below move down by the bar's height while it shows.
- **@Image is always rich text and one line** (user request: a text field
  that takes pictures, no switch, no bigger than a line): each picture shows
  as a chip, a mini thumbnail with its title (the file or URL name, "Pasted
  picture" for a clipboard picture) in `RichTextEdit(compact=True)`; no format
  bar, a 🖼 button beside it instead. 40 px high, growing a line at a time to
  120 when its chips and text wrap (`_fit_height`). The card still gets the
  picture itself. Any rich input takes pictures too (user request).
- In rich text, Enter starts a new item (sentence, meaning…), Shift+Enter a line
  break within one. `TextInput.value()` is an item of HTML per line: a
  paragraph, a list or a table.
- An empty Link input is the German word's Glosbe page (singular, without the
  article; from the word's text). With nothing typed and no picture, Preview
  shows a hint.
- **Preview** builds the card with `cards.manual_card(values, rich)` (same keys
  and HTML as `combine_meanings()`; plain text escaped, the word and meanings
  bold; inputs in `rich` used as their HTML, nothing forced; @Image's content is
  `image_html`, which @Image renders when no Glosbe picture is given; @Audio and
  the title use the text without formatting; a der/die/das word gets its gender
  colour; "New card" as the popup title without a word). `card["media"]` holds
  the pictures the values show. It calls `open_preview(card, parent)`: the
  usual popup with no Glosbe pictures to choose. The form closes once the note
  is added and otherwise keeps what was typed.
- The popup shows `card["media"]` pictures from memory and Add stores those
  still in a field (an edit may remove one). Their names, `dict_anki_pic_…`,
  never match `_GLOSBE_IMG_RE`, so choosing a Glosbe picture never swaps them.

## Rich text editor — `rich_text.py`

- Built on Qt's `QTextEdit` (no web view, no extra library: user's choice of
  "option 1"). **Pasting keeps the source's formatting** (user request): fonts,
  sizes (px/pt/keywords, headings), text colours, highlights, bold, italic,
  underline, strikethrough, overline, sub/superscript, small caps/case,
  links, lists (nested, ul/ol styles), tables (borders, padding, spans, cell
  backgrounds) and pictures. Not kept: page layout (columns, floats, block
  margins/alignment; the card's layout applies). **Ctrl+Shift+V** (also in the
  context menu after Paste) pastes plain text in the format where it goes.
- **A pasted page's own colours go** (beyond the request, to avoid white boxes
  and dark-on-dark text on night-mode cards): the text colour most of the pasted
  text has and the background behind most of it are dropped when that colour
  is neutral (grey, black or white). A coloured word, a coloured highlight and
  link colours stay. Copies from these editors (`application/x-dict-anki-rich`)
  keep all their colours.
- Links stay only to http(s) and mailto; others lose the link and Qt's default
  blue underline.
- **Pictures** pasted (clipboard picture: JPEG q90, PNG if transparent; "Copy
  image" in a browser uses the clipboard's picture, not a download), dropped,
  copied as files in the file manager, or opened with 🖼 go into `Pictures`
  (shared by the form's inputs): `dict_anki_pic_{SHA-1 of the bytes, 16 hex}.{ext}`,
  PNG/JPEG/GIF/WebP/BMP as they are, other formats Qt reads as PNG. Pictures
  in pasted HTML come from `data:` URLs, local files (programs' temporary
  copies) or are **downloaded** (synchronously, wait cursor; at most 12 per
  paste, 15 s in all, 15 MB each). Relative or failed ones are dropped with a
  red note under the input; 1-pixel placeholders are dropped silently. Once
  in, pictures load only from `Pictures`.
- **Display-only adjustments** (the editor is dark, #3c3c3c): text that can't be
  read there (dark colours, the editor's light text on a light highlight) shows
  lighter or darker; the card's real colour is kept in a user format property
  (`_CARD_COLOR`). Pictures show at most 320×200, or as 20 px chips centred
  on the line in a compact editor (`RichTextEdit.picture_format()`, chips drawn
  by `_chip_image()` from `Pictures.titles`); their card size is kept
  (`_CARD_WIDTH/_CARD_HEIGHT`, 0 = natural). Copying out of the editor gives
  the card version.
- `card_items(document)` is the export: compact inline HTML per paragraph
  (neighbouring runs with the same style share a `<span>`), `<ul>/<ol>` and
  `<table>` items; `items_html()` reads them back (switch restore).
  `cards.join_lines()` joins items with `<br>` except beside lists/tables;
  `cards.BLOCK_ITEM` tells them apart, and in sentences such an item is a
  `<div>`, not a `<p>`.

## Card assembly and field templates — `cards.py`

`card_pair` prepares each search row. `combine_meanings` joins checked meanings in
current list order into one note. Each Anki field has a template of @tokens, by
user request; anything can follow anything. **What is typed between tokens
appears between them, as typed** (user request): `@German word, @English word`
gives "der Eingang (noun), entrance …"; a space keeps them on one line and a new
line in the template (Enter) is a `<br>`. So word content is inline (`<span>`s,
lines split by `<br>`; `_inline_blocks()` converts Glosbe's English blocks).
Example sentences and `@Declension` are collapsed `<details>` sections and
`@Link` a right-aligned div: blocks on lines of their own, so `render_field()`
drops spaces and new lines typed right beside a block (they would only add an
empty line). Text is HTML-escaped. Tokens match case-insensitively with any
spacing; the longest name wins and `@Images` stays text.
A token written **`/@`** shows nothing but is still what the next `@Audio`
speaks: `/@German Sentence @Audio` puts only the sentences' sound in the field
(user request). A silenced `/@Audio` makes no clip. **`//` writes a `/`** (user
request), e.g. before a token: `//@German word`; a lone `/` elsewhere is text.

| Token | Content |
|---|---|
| `@German word` | Headword, article/plural, part of speech in its gender colour, nothing else (declension and link are separate tokens, by user request) |
| `@German Sentence` | German example sentences, deduplicated, one paragraph each, **collapsed under "Beispielsätze"** (as before templates; user request) |
| `@English word` | Each meaning + part of speech + definitions, one line each; no dividers or gaps |
| `@English Sentence` | English examples **collapsed under "Example sentences"**; a meaning's sentences share one paragraph joined by spaces |
| `@Declension` | Collapsed noun declension |
| `@Link` | Right-aligned `[+]` Glosbe link; **always last in the field** (bottom-right corner) wherever it is written |
| `@Audio` | Sound tag speaking the closest text token before it, shown or `/@` (skipping `@Audio`, `@Image`, `@Declension`, `@Link`), in that token's language; alone, the German word |
| `@Image` | Chosen picture's `<img>` (inline: Enter before it for a line of its own), or empty with **No image** |

- `render_field()` output is the exact field HTML: `<div style="text-align:center;
  color:black">…</div>`, or "" when nothing renders. **Everything centred except
  `[+]`; text black except the headword line: masculine red, feminine blue,
  neuter green** (user's colours, the same as Goethe Vocab List's own script).
  The explicit black matters: that note type's template script colours the whole
  de_word block by its first word. Gender comes from Glosbe's summary, else a
  noun's der/die/das; other parts of speech stay black.
- Saved settings: `config["templates"][model][field]`, `config["template_format"]
  = 2`. Templates saved before (format 1, when each content token began its own
  line) are rewritten once on start by `upgrade_template()`, a new line before
  each German/English/Image token that isn't first, so cards keep their look.
  Older one-option `config["mappings"]` convert via `LEGACY_OPTIONS` (German word
  → `@German word @Audio` / `@German Sentence` / `@Declension @Link` on three
  lines, English translation → `@English word` / `@English Sentence`,
  Declension/Image/Audio → their token, Skip/unknown → empty).
- TTS: German word speaks singular/plural (` | ` → `, `), never part of speech or
  links; English word speaks the meanings; sentences their plain text.
- Sentences and declension start collapsed via native `<details><summary>`;
  hover samples in Field Mapping show such a section by its summary. Sources are
  not included. Anki note templates determine actual generated cards; one note
  may yield multiple cards depending on chosen note type.

## Preview popup — `preview.py`, `widgets.py`

- By user request the popup is **the preview page from before the HTML-only
  version**: a `QFormLayout` row per field with a non-empty template, in a scroll
  area. Label: field name in bold, its template below (and an orange "not shown
  on any card" for fields no card displays); labels are not selectable. Widget: a
  `QTabWidget` with **Edit / Preview** (a `FieldView`, the rendered HTML, Arial
  20 px, on black: the user tried the app's native background and preferred
  black; a blue outline while editing) and **HTML** (`_SourceEdit`, a
  `QPlainTextEdit` with the field's source, styled by the app's
  `QPlainTextEdit` rule). The two stay in step: editing either marks the field
  dirty and updates the other (`_on_preview_edited` / `_on_source_edited`;
  `_show()` sets both).
- Row order comes from the note type's first card (`card_sides()` of
  `modelTemplates`, passed as `card_templates`): front fields, the fields its back
  adds, fields only other cards show, then fields no card shows. Without card
  templates: note order. Anki gets every field by name either way.
- Heights: a `QTabWidget` is as tall as its tallest page's size hint, whatever
  the size policies, so `FieldView` and `_SourceEdit` report their fitted height
  (the source: none) and the tabs have a Fixed vertical policy. Each row is as
  tall as its preview; while its HTML tab is open, at least 210 px.
- **Black is display only** (user request): the field HTML gets no background
  and keeps its `color:black` wrapper. `_render()` drops the wrapper's colour so
  the field's text shows in the view's white; `_edited_html()` re-wraps edits in
  the black wrapper, and Qt writes no colour for that default text.
- **The views are selectable and editable** (later user request). An edit marks
  the field dirty; **what the views hold is exactly what Add sends**
  (`fields()`), except `[sound:…]` tags whose clip doesn't exist (failed or still
  generating), which `_payload()` drops.
- Qt has no `<details>`: each becomes a ▸/▾ link that opens/closes it (closed
  first, as in Anki); `[sound:…]` becomes a 🔊 link that plays that clip. After an
  edit, `_edited_html()` rebuilds the field from Qt's document: each section from
  its header link to a named `section-end:N` anchor (put in the section's last
  `p`, `td`, `th` or `li`, so a list that ends it stays inside; + zero-width space, which
  Qt keeps) goes back into its `<details>`, a collapsed section keeps its hidden
  content, 🔊 links become sound tags again, stray markers go, and the result is
  wrapped in the black centred div. Qt rewrites edited markup (`<p align>`,
  `<span style>`); Anki shows it the same.
- A picture wider than 440 px shows 440 px wide in a view (display only; the
  field HTML keeps it as it is).
- `setHtml()` clears Qt's undo stack, so each view keeps field-HTML snapshots:
  Ctrl+Z/Ctrl+Y and the context menu's Undo/Redo walk them. Toggling a section is
  not an edit.
- Sound tags are there from the start: clip names depend only on the spoken
  text. Audio arriving never re-renders a field.
- Changing the picture re-renders untouched fields; an edited field keeps its
  text and only gets its Glosbe `<img>` swapped, removed (**No image**) or, if
  its template has `@Image`, inserted before the `[+]` link.
- Pictures are served by `loadResource()` from the dialog's shared image dict;
  views never load files or URLs from field HTML. A thumbnail arriving after it
  was chosen re-lays out the views (`markContentsDirty`), without `setHtml`.
- Never call `setHtml` during resize: Qt layout re-entry previously duplicated
  entire documents. Render only for changed content or explicit toggles.
- Optional image picker starts on **No image**; no thumbnail auto-selected.
  Select a thumbnail to include it; choose **No image** again to remove it.
  Right-click loaded thumbnail: **Copy**. Images and TTS load in separate QThreads.
- The fixed-height thumbnail strip never stretches; the preview takes the space.
- One `AudioWorker` generates every clip the templates need, in each token's
  chosen voice, German word first. The first clip of each run plays by itself;
  **Play** plays the first clip. **Regenerate** makes all clips again; Add is
  disabled meanwhile. **⚙ Settings** (beside Regenerate) picks the voices and
  speeds: see Voices below. A clip request is `(voice, text, speed)`.
- `[+]` opens matching HTTPS Glosbe page through OS browser. Other URL schemes
  and hosts are not opened by preview link handler.
- Closing popup stops/joins workers and releases temporary audio files.

## Anki and settings — `integrations.py`

- `anki(action, **params)` posts AnkiConnect v6 JSON to `http://127.0.0.1:8765`,
  checks HTTP status, raises on returned API errors. Never use `localhost`: on
  Windows it resolves to `::1` first and every request waited ~2 s for the IPv4
  fallback (AnkiConnect binds 127.0.0.1). A refused connection still takes ~2 s
  on Windows, so keep Anki calls off startup's UI thread.
- Add stores the selected image (`dict_anki_glosbe_img_{id}.jpg`) and each audio
  clip that the fields reference through `storeMediaFile`, then submits one
  `addNote`, tag `glosbe`, duplicates disallowed. No image selected means empty
  `@Image`, no image upload. A chosen image that cannot be downloaded stops Add.
- `note.fields` receives the rendered HTML verbatim, never double-escaped.
- Config: `~/.dict_anki.json`: last `deck`/`model`, per-model field `templates`,
  `template_format`, `tts` (`voices`, `speeds`: see Voices) and legacy
  one-option `mappings` (read only, for conversion). Keep legacy filename so
  existing user settings continue loading. Written as UTF-8; files from older
  Windows builds (ANSI code page, e.g. cp1252 `ö`) are read through a
  locale-encoding fallback. The main window passes its config dict to the
  preview, which saves it when voice Settings are saved.

## Voices — `tts.py`, `voice_settings.py`

- By user request, **⚙ Settings beside Regenerate** picks an engine, voice and
  speed for each spoken token (`cards.SPOKEN`: German word and German Sentence
  speak German, English word and English Sentence English). Choices persist in
  `config["tts"]["voices"]` and `["speeds"]` until changed (Save; Cancel keeps
  the saved ones). `tts.token_voices()` gives `{token: (voice, speed)}`, dropping
  unknown voices (an old `azure/…` one) and voices of the other language; such
  tokens use `cards.DEFAULT_VOICES`, Google's `google/de` and `google/en` at
  normal speed (the only voices before Settings).
- Speed is a percentage of normal (`tts.speeds()`, by user request): Edge and
  Piper offer 0.5×–2× (50, 60 … 200; Edge `rate="-20%"`, Piper `length_scale`
  = the voice's / speed), Google only Normal or Slow (`slow=True`, stored as
  50). Changing engine keeps the nearest speed the new one offers. Edge pads a
  short word to a minimum length, so its speed shows on sentences.
- Voice ids are `engine/name`; `tts.VOICES` is a fixed catalogue. Azure Speech
  was removed by user request.
  - `google`: gTTS. `google/en-co.uk` etc. pass gTTS's `tld` (accent).
  - `edge`: Microsoft Edge's Read Aloud neural voices via `edge-tts`. Free, no
    key, but an unofficial use of Microsoft's service that could stop working.
    German voices are Tanja and Christoph only (Germany; user request: no
    Austrian or Swiss). Katja, Conrad, Amala, Killian, Seraphina and Florian
    (listed on edge-tts.com) are accepted but, as of December 2026, answer in
    Tanja's or Christoph's voice (same length audio on long sentences), so they
    were removed by user request; Bernd, Elke, Gisela, Kasper, Klarissa, Klaus,
    Louisa, Maja and Ralf are refused (close code 1007). Before adding a voice,
    check it isn't one of these two under another name.
  - `piper`: offline, `piper-tts` (`from piper_tts import PiperVoice`; `import
    piper` is deprecated). A voice downloads once from Hugging Face
    `rhasspy/piper-voices` into `%LOCALAPPDATA%\dict-anki\piper-voices`
    (Linux: `$XDG_DATA_HOME` or `~/.local/share`, then `dict-anki/piper-voices`)
    through `.part` files, with progress; an interrupted worker stops it. Loaded
    voices stay cached; a lock runs one Piper job at a time. Output is WAV.
- **Only the chosen voices are called** (user request): the preview generates
  just the clips its templates need, in their voices; opening Settings calls
  nothing. **▶ Preview** speaks that token's text from this card (a fixed
  sample if the card has none), once per voice and speed, then replays it from
  memory; a clip the card already has (passed in as `clips`) plays without a
  call. On Save, clips already heard become the card's clips; only clips in
  voices not heard yet are generated.
- After Save, untouched fields re-render; edited fields keep their edits, with
  each changed clip's `[sound:…]` tag renamed to the new voice's file.
- File names, `audio_filename(voice, text, speed)`: `{engine}-{SHA-1 in five
  groups of eight}.mp3` (HyperTTS convention; Piper `.wav`). Google's default
  voices at normal speed hash as before (German: the text alone, English:
  `"en:"` + text), so earlier clips are reused. Any other voice hashes
  `"{voice}:{text}"`, plus `":{speed}%"` when not normal, so no voice or speed
  overwrites a clip that existing cards play.
- No silent fallback to another engine: a failed clip shows "⚠ {engine}: reason"
  (Regenerate retries; Settings picks another voice), and Add leaves its tag out.
- All engines replace ` | ` with `, ` when speaking singular/plural.

## Regression checks and verification boundaries

`test_glosbe.py` covers parser/URL handling, sanitized HTML, noun forms and
gender, centred declension, grammar request failure, selection/filter/copy,
template parsing/rendering (text between tokens kept as typed, new lines, //,
inline tokens, no empty lines beside blocks, separate @Declension, @Link last,
/@ silent tokens, gender colours, escaping, format-1 template upgrade,
card_sides), collapsed German/English sentences, @Audio sources and languages,
the @ completer (filter, Enter, Tab, undo) and Enter for a new line, hover
samples, legacy mapping conversion, fields no card shows, voices (per-token
choice, speed and persistence, clip names, each engine's request and speed
mocked, Piper download and cancel, Settings beside Regenerate, no generation on
opening Settings, ▶ Preview once then from memory or from the card's clips, Save
renaming sound tags in edited fields and reusing previews), Insert (button left
of Preview, form inputs from the templates, no @Audio row, @Image always
rich and one line: Ctrl+V picture, file copied, 🖼 file and rejection, text,
titled 20 px chips centred on the line, no format bar; manual card HTML
and link, card media shown in the popup without download and stored on Add
only while in a field; the rich text switch: on by default, none on Link, text
kept, the format bar only on the focused input, bar/Ctrl+I formatting, colours, a picture in a sentence, off/on restore; paste
keeping fonts/sizes/colours/links/highlights while dropping page colours and
javascript: links; lists and tables; picture downloads once per address,
data: URLs, failures, "Copy image"; display-only colours with real ones
exported; copy/paste between editors; Ctrl+Shift+V and its menu entry; rich
card HTML with plain speech; a list ending a collapsed section kept inside it
after a preview edit; wide pictures narrowed in the preview), the row preview (first
card's order, name + template labels, Edit / Preview and HTML tabs kept in step,
black display with black text shown white but stored black), its field views
(selectable/editable, an edit keeping collapsed sections, sound tag and [+],
toggles after edits, Ctrl+Z, 🔊 click playback, a late picture actually drawn,
picture swaps in an edited field, no resize re-render), payload == preview
(edits included; missing clips' tags dropped), media stored only when
referenced, result-row text selection/copy and checkbox click/Space toggling,
which labels are (not) selectable, compact English formatting, threaded Anki
loading and saved-choice selection, uncrushed scrolling field mapping, the
all-empty preview guard, the 127.0.0.1 URL and UTF-8/legacy config encoding.
Tests must not create notes in user's live collection.

Live GUI checks use real search, typing @, popup toggles and loaded thumbnails;
inspect screenshots, not only imports. Qt cursor positions count UTF-16 units:
🔊 is two. AnkiConnect `canAddNotes` validates payload acceptance without
creating a note; it does not prove final template rendering (render the
templates in a Chromium browser for that, as above). With Anki closed, live
checks can still pass known card templates to the preview and skip
`canAddNotes`.

## Icons and compatibility

- `_render_icon_pixmap()` draws ♾ on dark rounded square. Render icons with native
  Qt platform plugin; headless/offscreen font rendering may produce an empty box.
- Startup writes icon to `~/.local/share/icons/hicolor/256x256/apps/dict-anki.png`.
- `setApplicationName("dict-anki")` matches desktop `StartupWMClass=dict-anki`.
- Legacy `dict-anki` / `dict_anki` config/media/desktop identifiers are compatibility
  names only. Dictionary, grammar and image requests use Glosbe; audio uses the
  chosen TTS engines.
