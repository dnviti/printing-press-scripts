# printing-press-scripts

Automation scripts for photo printing. **This repository stores only scripts,
documentation and the launcher — no photos, images or assets** (those stay in
the working folder and are excluded via `.gitignore`).

## mtg_deck_images.py

Downloads card images for an **mtgprint-format deck list** from
[Scryfall](https://scryfall.com/docs/api) and upscales them 4× with the
locally installed **Upscayl** CLI (`upscayl-bin.exe`, the Real-ESRGAN backend
that ships with Upscayl). The result is a folder of print-ready card images.

Deck list format — one card per line:

```text
<quantity> <card name> (<set code>) <collector number>

1 Adrix and Nev, Twincasters (mkc) 198
1 Ape (tm3c) 14
1 Mana Breach (plst) EXO-38
1 Tam, Observant Sequencer // Deep Sight (sos) 237
```

Token entries use their Scryfall token set codes (`tm3c`, `thob`, …) and
"The List" printings use non-numeric collector numbers (`EXO-38`) — both work
directly. Split/adventure cards get their single combined image; true
double-faced cards get one image per face (`_front` / `_back`).

Output layout (`--out DIR`, default `<deck>_images` next to the deck):

```text
images/000_Adrix and Nev, Twincasters.png    original 744×1040 PNG from Scryfall
upscaled/000_Adrix and Nev, Twincasters.png  Upscayl output (4×, print-ready)
```

Only the Python standard library is required (no pip installs).

### Usage

```text
python mtg_deck_images.py DECK.txt [options]
```

| Option | Meaning |
| --- | --- |
| `DECK.txt` | mtgprint-format deck list (UTF-8 or UTF-16) |
| `--out DIR` | output root (default: `<deck>_images` next to the deck) |
| `--no-upscale` | only download images, skip Upscayl |
| `--scale N` | Upscayl upscale factor, 2/3/4 (default **4**) |
| `--model NAME` | Upscayl model (default `ultramix-balanced-4x`) |
| `--upscayl PATH` | path to `upscayl-bin.exe` (default: auto-detect) |
| `--models DIR` | Upscayl models directory (default: next to the binary) |
| `--faces all\|front` | which faces of multi-faced cards to download (default `all`) |
| `--workers N` | parallel image downloads (default 6) |
| `--force` | re-download and re-upscale everything |
| `--dry-run` | resolve every card and print the plan, download nothing |

### Notes

- **One image per unique card** (a card printed 4× still downloads once); the
  quantity is shown in the console summary — set the copy count at print time.
- **Re-run safe**: already-downloaded images are skipped and only still-missing
  upscaled images are sent to Upscayl; `--force` redoes everything.
- Upscayl is auto-detected at `C:\Program Files\Upscayl\resources\bin\`; set
  `UPSCAYL_BIN` or pass `--upscayl` if it lives elsewhere.
- Other bundled Upscayl models: `realesrgan-x4plus` is *not* shipped — the
  available ones are `high-fidelity-4x`, `digital-art-4x`, `remacri-4x`,
  `ultrasharp-4x`, `upscayl-standard-4x`, `upscayl-lite-4x` and the default
  `ultramix-balanced-4x`. Try `--model ultrasharp-4x` for extra-sharp text.

### Examples

```text
# Download + upscale the whole deck
python mtg_deck_images.py "D:\decks\my-deck.txt"

# Just download (no Upscayl)
python mtg_deck_images.py my-deck.txt --no-upscale

# Upscale 4x with a sharper model, into a custom folder
python mtg_deck_images.py my-deck.txt --out "D:\print" --model ultrasharp-4x
```

## create_photo_pages.py

Builds A4 print pages from a folder of photos, exactly like the hand-made
"Foglio N" Inkscape sheets:

- **A4 page** (210 × 297 mm)
- **4 photos per page**, one in each corner
- every photo fitted so its **short side is 100 mm** (final size 100 × 133.4 mm, 3:4)
- landscape photos are **rotated 90°** into the portrait slots
- **CORNER BLEED (generated)**: at every photo corner a small **generated wedge**
  extends **2 mm** past the edge (`--bleed`), filled with the photo's own corner
  colour, so cutting errors at the corners never leave a white edge — the real
  photo is never cropped or stretched
- dashed **cut guides** are drawn on the pages (`--no-cut-lines` to hide them)
- 10 mm gutter between the two columns, photos flush with the page edges
- EXIF camera orientation is honoured

For every group of photos a folder **`Foglio N`** is created containing the
photos and the page **`foglioN.svg`** (open in Inkscape or a browser and print
at 100 % on A4). At the end a single multi-page PDF **`stampe.pdf`** with all
the generated pages is written automatically, rasterized at **1200 dpi** so
the prints match photo-printer resolution.

## Requirements

- [Python 3.9+](https://www.python.org/downloads/)
- Pillow: `pip install pillow`
- HEIC/HEIF photos: `pip install pillow-heif` (optional)

> The original working folder bundles a **portable Python** in `_pyportable\`
> (Python 3.13 + Pillow + pillow-heif; not tracked in this repository), so
> `run.bat` works there out of the box:
>
> ```text
> run.bat                       (process the current folder)
> run.bat D:\photos\batch-2 --start 6
> ```
>
> On any other machine: `pip install pillow` then
> `python create_photo_pages.py [INPUT_FOLDER]`.

## Usage

```text
python create_photo_pages.py [INPUT_FOLDER] [options]
```

| Option | Meaning |
| --- | --- |
| `INPUT_FOLDER` | folder with the photos (default: current folder) |
| `--out DIR` | where the `Foglio N` folders go (default: the input folder) |
| `--per-page N` | photos per page (default 4; a final partial page is allowed) |
| `--start N` | first "Foglio" number (default: continue after the highest existing one) |
| `--rotate cw\|ccw` | rotation direction for landscape photos (default `cw`) |
| `--move` | move photos into the page folders instead of copying |
| `--overwrite` | rebuild pages whose `Foglio N` folder already exists |
| `--no-pdf` | do not write the combined PDF (a PDF is generated automatically) |
| `--dpi N` | resolution of the PDF pages (default **1200**, matching printers; use `--dpi 600` if the PDF gets too large) |
| `--bleed N` | **generated corner bleed** in mm — a small wedge at each photo corner, filled with the photo's corner colour (default **2**, max 5) |
| `--no-cut-lines` | do not draw the dashed cut guides on the pages |

## Examples

```text
# Process all images in the current folder, continue folder numbering,
# write stampe.pdf (1200 dpi) with all pages at the end
python create_photo_pages.py

# Process a specific folder, start at "Foglio 6"
python create_photo_pages.py "D:\photos\batch-2" --start 6

# Photos come out rotated the wrong way? Flip the direction
python create_photo_pages.py --rotate ccw
```

The script is safe to re-run: photos that already live in a `Foglio N` folder
are skipped (so running it again on the same folder does nothing), an existing
`Foglio N` folder is only rebuilt with `--overwrite`, and photos are copied,
not moved (unless `--move`).
