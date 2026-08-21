# printing-press-scripts

Automation scripts for photo printing. **This repository stores only scripts,
documentation and the launcher — no photos, images or assets** (those stay in
the working folder and are excluded via `.gitignore`).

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
