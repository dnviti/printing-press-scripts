# printing-press-scripts

Automation scripts for photo printing. **This repository stores only scripts,
documentation and the launcher — no photos, images or assets** (those stay in
the working folder and are excluded via `.gitignore`).

## mtg_custom_card.py

Prepares **one custom card** (e.g. an MTGcardBuilder.com export) with the
**official Magic card back** and prints it through `mtg_deck_images.py`
(same sheets, bleed, cut lines, Upscayl and **price**).

- **Front**: the credit line in the bottom black border
  (`NOT FOR SALE   MTGcardBuilder.com`) is removed and `NOT FOR SALE` is
  written back centred, same height and colour (`--front-text`,
  `--keep-front-border`). Transparent rounded corners become black.
- **Back**: `--back IMAGE`, or without it the official back is downloaded from
  Scryfall; `NOT FOR SALE` is written in its bottom border (`--back-text`).
- **Deck**: writes `<front>-deck.txt` with `9 <front>-front.png // <front>-back.png`
  (`--copies`, rounded up to full 9-card sheets; `--no-fill` keeps it exact)
  and runs `mtg_deck_images.py` on it; every other option
  (`--no-upscale`, `--price`, `--dpi`, `--out`, …) is passed on. Result:
  `stampe-dfc.pdf` — all fronts sheets, then all backs sheets with the grid
  mirrored left-right, so a backs sheet turned over along the long edge and
  glued under its fronts sheet lines every back up with its front
  (`--duplex` alternates the sheets for duplex printing). Each card counts as
  2 prints; `--holo` doubles the fronts' price (`--holo-backs`: backs too).

```
python mtg_custom_card.py black-fra.png                 # back from Scryfall
python mtg_custom_card.py black-fra.png --back back.png --copies 65 --holo   # 72 cards, 8 sheets
run-custom-card.bat black-fra.png
```

## mtg_deck_images.py

Downloads card images for an **mtgprint-format deck list** from
[Scryfall](https://scryfall.com/docs/api), upscales them 4× with the
locally installed **Upscayl** CLI (`upscayl-bin.exe`, the Real-ESRGAN backend
that ships with Upscayl), and finally writes two print PDFs, both rasterized
at **1200 dpi**:

- **`stampe.pdf`** — every NORMAL card instance (deck line × quantity —
  repeated cards and qty > 1 included), 9 per sheet (3×3), with a
  **generated ~1 mm bleed ring** around every card (the card's own edge
  colours are mirrored outward, so cutting errors never show paper white) and
  **solid black cut lines in the empty space between and around the cards**
  (0.25 mm thick, never over a card, extending to the page borders — ideal for
  cutting with a press + die).
- **`stampe-dfc.pdf`** — the **double-faced cards** on dedicated
  complementary sheets: all fronts, then all backs (`--duplex` alternates
  them for **duplex, long-edge flip**). The back sheets mirror the
  **grid** left-right (back position 3 ↔ front position 1, …) while the images
  stay straight, so turning the back sheet over and gluing it under the front
  sheet lines every back up with its own front.

**Printer-agnostic sizes**: the PDF page is the printer's *printable area* —
A4 minus the automatic border margin (`--printer-margin`, **4 mm** by
default) — and every card is drawn at exactly **63.5 × 88.9 mm**. Whether the
driver scales-to-fit or prints at actual size, the cards always come out at
the correct MTG size: print at **100% / actual size**. Use `--printer-margin 0`
for a borderless printer.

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

**Local image files instead of cards** — a deck line may also point at an
image already on this machine (PNG/JPG/WebP/BMP/…), in which case nothing is
downloaded and the file is printed like a normal single-face card:

```text
<quantity> <path to the image>      9 C:\Users\me\designs\teto-angel.png
<path to the image>                 a bare path means 1 instance
<quantity> <front> // <back>        9 black-fra-front.png // black-fra-back.png
```

A `front // back` line is a local **double-faced** card (e.g. a custom card
with its own back): it goes to `stampe-dfc.pdf` with the Scryfall
double-faced cards and counts as 2 prints.

The path is tried as written, then relative to the deck file's folder, then
the current directory (an example is `letizia-design.txt`). Quantity, price,
bleed, cut lines and every other print setting apply unchanged. Art already at
the printed card size for the chosen `--dpi` (~3000 × 4200 px at 1200 dpi) is
used as-is; smaller files are converted to PNG and sent through the same
Upscayl batch as the downloaded cards.

Output layout (`--out DIR`, default `<deck>_images` next to the deck):

```text
images/000_Adrix and Nev, Twincasters.png    original 744×1040 PNG from Scryfall
upscaled/000_Adrix and Nev, Twincasters.png  Upscayl output (4×, print-ready)
stampe.pdf                                   normal cards, 9 per sheet, 1200 dpi
stampe-dfc.pdf                               double-faced cards (front/back sheets)
```

Downloads/upscaling need only the Python standard library; the PDF step
additionally needs Pillow: `pip install pillow`.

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
| `--no-pdf` | do not write the print PDFs (written automatically otherwise) |
| `--dpi N` | PDF resolution (default **1200**; use `--dpi 600` if the PDF gets too large) |
| `--bleed MM` | generated bleed ring around every card, mirrored from the card's edge colours (default **1**; `0` disables) |
| `--printer-margin MM` | automatic margin the printer adds on each sheet border: the PDF page becomes the printable area, so cards always print at 63.5 × 88.9 mm (default **4**; `0` = borderless printer) |
| `--gap MM` | space between cards so the bleed rings fit (default: auto) |
| `--no-cut-lines` | do not draw the dashed cut lines on the sheets |
| `--holo` | holographic paper: price per print ×2 (double-faced cards: fronts only) |
| `--holo-backs` | with `--holo`, the double-faced backs are holographic too |
| `--no-price-label` | no price at the bottom of the PDF pages (still shown on the console) |
| `--duplex` | `stampe-dfc.pdf` alternates fronts/backs sheets instead of all fronts then all backs |
| `--price EUR` | price per card print, shown in the console and in the PDF header (default **0.25**; double-faced cards count as 2 prints) |
| `--dry-run` | resolve every card and print the plan, download nothing |

### Notes

- **One image per unique card** (a card printed 4× still downloads once); the
  quantity is shown in the console summary — set the copy count at print time.
- **Errors go to `errors.log`**: every problem with a card (unparsed line,
  unresolved card, missing image, failed download, missing upscaled output) is
  printed and also appended, timestamped, to `<out>/errors.log` — check that
  file after a run to see exactly which cards failed.
- **Re-run safe**: already-downloaded images are skipped and only still-missing
  upscaled images are sent to Upscayl; `--force` redoes everything.
- **All instances are in the PDF**: every deck line counts its quantity, so a
  card listed twice or with qty > 1 appears that many times in `stampe.pdf`.
  Downloads/upscaling stay deduplicated (one image per unique card) — only the
  PDF repeats the images.
- **Double-faced cards live in their own PDF (`stampe-dfc.pdf`)**: all DFC
  fronts on their sheets, then all backs on matching sheets (`--duplex`:
  front, back, front, back… for long-edge flip). The back sheets
  mirror the **grid left-right** (back position 3 ↔ front position 1, …) while
  the back images stay **straight** — print both, turn the back sheet over and
  glue it under the front sheet, and every back lands exactly under its own
  front, reading correctly.
- **Price in the console and split on the PDF pages**: at the end of a run the
  script prints the total price (`<prints> x <price> EUR = <total> EUR`; a
  double-faced card counts as 2 prints). On every PDF page the labels are split
  so they never cross the cut lines: the **source deck file** top-left (so you
  know who the prints are for), the **page number** (`x/y`) top-right, and the
  **price of that PDF** at the bottom. Change the rate with `--price`.
- **Bleed + cut lines never enter the cut**: a ~1 mm generated bleed ring
  around every card extends the card's own edge colours (mirrored outward), so
  a cutting error up to ~1 mm never shows paper white. Solid black cut lines
  run in the empty space between and around the cards (0.25 mm thick, never
  over a card) and extend to the page borders.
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

# Skip Upscayl; PDF still generated from the original images
python mtg_deck_images.py my-deck.txt --no-upscale --no-pdf

# Deck made only of local designs (9 instances fill one 9-card sheet)
python mtg_deck_images.py letizia-design.txt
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

## Webapp: generatore web dei PDF delle carte custom (`webapp/`)

Interfaccia web di `mtg_custom_card.py`: si carica il fronte (e, se si vuole, un
retro; altrimenti il retro ufficiale standard in `webapp/assets/`), si scelgono
copie e impaginazione (prima tutti i fronti poi tutti i retri, oppure alternati
per il fronte/retro) e si scarica il PDF. Nessun prezzo: il PDF è generato con
`--no-price-label` e le righe del registro sui prezzi non vengono mostrate.

* Accesso solo su invito: al primo avvio viene creato l'amministratore
  (`ADMIN_EMAIL` / `ADMIN_PASSWORD`, cambio password obbligatorio al primo
  accesso); dalla pagina **Utenti** l'amministratore crea i link di invito
  (validi 7 giorni, monouso), disattiva, promuove o elimina gli utenti.
* Dati in `DATA_DIR` (default `/data`, volume persistente): database SQLite e
  lavori, cancellati dopo `RETENTION_DAYS` giorni (default 7).
* `SECRET_KEY` firma i cookie di sessione (se manca viene generata e salvata in `DATA_DIR/secret_key`).
* Immagine: `ghcr.io/dnviti/printing-press-web`, costruita da
  `.github/workflows/webapp-image.yml` a ogni push su `main` (tag `latest` e
  `sha-<commit>`).

In locale:

```
pip install -r webapp/requirements.txt
DATA_DIR=./data COOKIE_SECURE=0 SECRET_KEY=dev ADMIN_EMAIL=me@example.com \
  ADMIN_PASSWORD=cambiami123 uvicorn webapp.app:app --port 8080
```
