#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
create_photo_pages.py
=====================

Automatically build A4 print pages from a folder of photos, replicating the
layout of the hand-made "Foglio N" Inkscape sheets:

  * A4 page (210 x 297 mm)
  * 4 photos per page, one in each corner
  * each photo is fitted so its SHORT side is exactly 100 mm
    (slot size 100 x 133.4 mm, i.e. 3:4 portrait)
  * landscape photos are rotated 90 deg into the portrait slots
  * 10 mm gutter between the two columns, photos flush with the page edges
    (identical to the manual SVG sheets)

For every group of N photos a folder "Foglio <k>" is created containing the
photos plus an SVG page ("foglio<k>.svg"), ready to open in Inkscape or a
browser and print at 100% on A4.  At the end a single multi-page PDF
("stampe.pdf") with all the generated pages is written automatically.

The script only needs Pillow:

    pip install pillow

Usage
-----
    python create_photo_pages.py [INPUT_FOLDER] [options]

Examples
--------
    # Process every image in the current folder; continue numbering after
    # the existing "Foglio N" folders, write stampe.pdf at the end.
    python create_photo_pages.py

    # Process a specific folder, start at "Foglio 6".
    python create_photo_pages.py "D:\\photos\\batch-2" --start 6

    # Photos come out rotated the wrong way?  Flip the rotation direction.
    python create_photo_pages.py --rotate ccw
"""

from __future__ import annotations

import argparse
import io
import re
import shutil
import sys
import urllib.parse
from pathlib import Path

try:
    from PIL import Image, ImageOps
    HAS_PIL = True
except ImportError:  # pragma: no cover
    HAS_PIL = False

# ---------------------------------------------------------------------------
# Page geometry (millimetres) - matches the manual SVG sheets
# ---------------------------------------------------------------------------
PAGE_W_MM = 210.0                 # A4 width
PAGE_H_MM = 297.0                 # A4 height
SLOT_W_MM = 100.0                 # photo short side
SLOT_H_MM = 133.4                 # photo long side (short side * 4 / 3)
GUTTER_X_MM = PAGE_W_MM - 2 * SLOT_W_MM        # 10 mm between the columns
SLOT_Y_BOTTOM = PAGE_H_MM - SLOT_H_MM          # 163.6 mm -> bottom edge = 297

COL_X = (0.0, SLOT_W_MM + GUTTER_X_MM)         # left column, right column
# (x, y) of each corner slot, in the order photos are placed on a page:
# 0 top-left, 1 top-right, 2 bottom-left, 3 bottom-right
SLOTS = (
    (COL_X[0], 0.0),
    (COL_X[1], 0.0),
    (COL_X[0], SLOT_Y_BOTTOM),
    (COL_X[1], SLOT_Y_BOTTOM),
)
MAX_PER_PAGE = len(SLOTS)                      # 4

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
HEIC_EXTENSIONS = {".heic", ".heif"}

try:
    import pillow_heif  # optional: enables Apple HEIC/HEIF photos
    pillow_heif.register_heif_opener()
    PHOTO_EXTENSIONS |= HEIC_EXTENSIONS
except ImportError:
    pass

FOGLIO_RE = re.compile(r"^foglio\s*(\d+)$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def natural_key(name: str):
    """Sort "IMG_2.jpg" before "IMG_10.jpg" (natural sort)."""
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", name)]


def load_photo(path: Path) -> Image.Image:
    """Open an image, honouring the camera EXIF orientation."""
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    if img is None:
        raise ValueError("unsupported image")
    return img.convert("RGB")


def photo_is_landscape(path: Path) -> bool:
    """True when the photo appears landscape after EXIF orientation."""
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    w, h = img.size
    return w > h


def next_free_foglio(out_dir: Path) -> int:
    """First free 'Foglio N' number after the existing ones."""
    highest = 0
    if out_dir.is_dir():
        for entry in out_dir.iterdir():
            if entry.is_dir():
                m = FOGLIO_RE.match(entry.name)
                if m:
                    highest = max(highest, int(m.group(1)))
    return highest + 1


def xml_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;"))


# ---------------------------------------------------------------------------
# SVG page generation
# ---------------------------------------------------------------------------
def image_tag(path: Path, landscape: bool, sx: float, sy: float, rotate_dir: str) -> str:
    """One <image> element placed in the slot whose top-left is (sx, sy).

    Portrait photos are placed directly (the 3:4 slot fits them exactly).
    Landscape photos are rotated 90 deg so their long side becomes vertical.
    `preserveAspectRatio="xMidYMid slice"` centre-crops photos whose aspect
    ratio is not 3:4, so nothing is ever distorted and the short side stays
    100 mm.

    The rotated placement formulas reproduce the numbers found in the manual
    sheets (foglio3/4.svg use rotate(90) with x=sy, y=-(sx+100);
    foglio1/2.svg use rotate(-90) with x=-sy-133.4, y=sx).
    """
    href = urllib.parse.quote(path.name, safe="")
    href = xml_escape(href)
    if landscape:
        if rotate_dir == "cw":        # rotate(90): original top ends up on the right
            x, y = sy, -(sx + SLOT_W_MM)
            transform = ' transform="rotate(90)"'
        else:                         # rotate(-90): original top ends up on the left
            x, y = -(sy + SLOT_H_MM), sx
            transform = ' transform="rotate(-90)"'
        return (
            f'    <image x="{x:g}" y="{y:g}" width="{SLOT_H_MM:g}" height="{SLOT_W_MM:g}"'
            f' preserveAspectRatio="xMidYMid slice" xlink:href="{href}"{transform}/>\n'
        )
    return (
        f'    <image x="{sx:g}" y="{sy:g}" width="{SLOT_W_MM:g}" height="{SLOT_H_MM:g}"'
        f' preserveAspectRatio="xMidYMid slice" xlink:href="{href}"/>\n'
    )


def build_svg(page: list[tuple[Path, bool]], out_svg: Path, rotate_dir: str) -> None:
    """Write an A4 SVG page with the photos of `page` in the corner slots."""
    tags = []
    for (sx, sy), (photo, landscape) in zip(SLOTS, page):
        tags.append(image_tag(photo, landscape, sx, sy, rotate_dir))

    svg = (
        '<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
        '<!-- Generated by create_photo_pages.py -->\n'
        '<svg xmlns="http://www.w3.org/2000/svg"\n'
        '     xmlns:xlink="http://www.w3.org/1999/xlink"\n'
        f'     width="{PAGE_W_MM:g}mm" height="{PAGE_H_MM:g}mm" viewBox="0 0 {PAGE_W_MM:g} {PAGE_H_MM:g}">\n'
        + "".join(tags)
        + "</svg>\n"
    )
    out_svg.write_text(svg, encoding="utf-8")


# ---------------------------------------------------------------------------
# PDF page generation
# ---------------------------------------------------------------------------
def _render_page_pdf(page: list[Path], rotate_dir: str, dpi: int) -> tuple[bytes, int, int]:
    """Raster one A4 page at `dpi` and return it as JPEG bytes."""
    mm_to_px = dpi / 25.4
    page_w = round(PAGE_W_MM * mm_to_px)
    page_h = round(PAGE_H_MM * mm_to_px)
    slot_w = round(SLOT_W_MM * mm_to_px)
    slot_h = round(SLOT_H_MM * mm_to_px)
    gutter = page_w - 2 * slot_w
    col_x = (0, slot_w + gutter)
    slot_y_bottom = page_h - slot_h
    slot_positions = ((col_x[0], 0), (col_x[1], 0),
                      (col_x[0], slot_y_bottom), (col_x[1], slot_y_bottom))

    canvas = Image.new("RGB", (page_w, page_h), "white")
    for (px, py), photo in zip(slot_positions, page):
        img = load_photo(photo)
        if img.width > img.height:          # landscape -> rotate into portrait slot
            img = img.rotate(-90 if rotate_dir == "cw" else 90, expand=True)
        img = ImageOps.fit(img, (slot_w, slot_h), Image.LANCZOS,
                           centering=(0.5, 0.5))
        canvas.paste(img, (px, py))
        img.close()
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=95)     # high quality for printing
    canvas.close()
    return buf.getvalue(), page_w, page_h


def build_pdf(pages: list[list[Path]], out_pdf: Path, rotate_dir: str, dpi: int) -> None:
    """Write a single multi-page A4 PDF with all the generated pages.

    Each page is a full-page raster at `dpi` (1200 by default, matching
    photo-printer resolution).  The PDF is written incrementally, one page
    at a time, so a 1200 dpi job never needs all pages in memory at once.
    """
    mm_to_pt = 72.0 / 25.4
    page_w_pt = PAGE_W_MM * mm_to_pt         # 595.28 pt (A4)
    page_h_pt = PAGE_H_MM * mm_to_pt         # 841.89 pt
    n = len(pages)
    n_objects = 3 * n + 2                    # objects 1..3n+2 (catalog, pages, then 3/page)
    page_obj = lambda i: 3 + 3 * i           # object number of page i
    image_obj = lambda i: 4 + 3 * i
    contents_obj = lambda i: 5 + 3 * i

    with open(out_pdf, "wb") as f:
        f.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0] * (n_objects + 1)      # indices 0..n_objects (0 = free entry)

        # object 1: catalog, object 2: pages tree
        offsets[1] = f.tell()
        f.write(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
        kids = b" ".join(b"%d 0 R" % page_obj(i) for i in range(n))
        offsets[2] = f.tell()
        f.write(b"2 0 obj\n<< /Type /Pages /Kids [%s] /Count %d >>\nendobj\n"
                % (kids, n))

        for i, page in enumerate(pages):
            jpeg, w, h = _render_page_pdf(page, rotate_dir, dpi)
            contents = b"q %.2f 0 0 %.2f 0 0 cm /Im0 Do Q" % (page_w_pt, page_h_pt)

            offsets[page_obj(i)] = f.tell()
            f.write(b"%d 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f]\n"
                    b"   /Resources << /XObject << /Im0 %d 0 R >> >>\n"
                    b"   /Contents %d 0 R >>\nendobj\n"
                    % (page_obj(i), page_w_pt, page_h_pt, image_obj(i), contents_obj(i)))

            offsets[image_obj(i)] = f.tell()
            f.write(b"%d 0 obj\n<< /Type /XObject /Subtype /Image /Width %d /Height %d\n"
                    b"   /ColorSpace /DeviceRGB /BitsPerComponent 8\n"
                    b"   /Filter /DCTDecode /Length %d >>\nstream\n"
                    % (image_obj(i), w, h, len(jpeg)))
            f.write(jpeg)
            f.write(b"\nendstream\nendobj\n")
            del jpeg

            offsets[contents_obj(i)] = f.tell()
            f.write(b"%d 0 obj\n<< /Length %d >>\nstream\n" % (contents_obj(i), len(contents)))
            f.write(contents)
            f.write(b"\nendstream\nendobj\n")

        xref_pos = f.tell()
        f.write(b"xref\n0 %d\n" % (n_objects + 1))
        f.write(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            f.write(b"%010d 00000 n \n" % off)
        f.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                % (n_objects + 1, xref_pos))


# ---------------------------------------------------------------------------
# Main flow
# ---------------------------------------------------------------------------
def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Build A4 print pages (4 photos per page, short side 100 mm) "
                    "from a folder of photos, like the manual 'Foglio N' sheets.")
    parser.add_argument("input", nargs="?", default=".",
                        help="folder with the photos (default: current folder)")
    parser.add_argument("--out", metavar="DIR", default=None,
                        help="where to create the 'Foglio N' folders "
                             "(default: the input folder)")
    parser.add_argument("--per-page", type=int, default=MAX_PER_PAGE,
                        help=f"photos per page (default: {MAX_PER_PAGE}); "
                             f"a final partial page is allowed")
    parser.add_argument("--start", type=int, default=None,
                        help="first 'Foglio' number (default: continue after "
                             "the highest existing 'Foglio N' folder)")
    parser.add_argument("--rotate", choices=("cw", "ccw"), default="cw",
                        help="direction landscape photos are rotated into the "
                             "portrait slots (default: cw, as in foglio3/4.svg)")
    parser.add_argument("--move", action="store_true",
                        help="move photos into the page folders instead of copying")
    parser.add_argument("--overwrite", action="store_true",
                        help="regenerate pages whose 'Foglio N' folder already exists")
    parser.add_argument("--no-pdf", action="store_true",
                        help="do not write the combined multi-page PDF "
                             "(a PDF is generated automatically otherwise)")
    parser.add_argument("--dpi", type=int, default=1200,
                        help="resolution of the PDF pages (default: 1200, "
                             "matching photo printers; lower it with --dpi 600 "
                             "if the PDF gets too large)")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)

    if not HAS_PIL:
        print("ERROR: Pillow is required. Install it with:\n"
              "    pip install pillow", file=sys.stderr)
        return 1
    if not 1 <= args.per_page <= MAX_PER_PAGE:
        print(f"ERROR: --per-page must be between 1 and {MAX_PER_PAGE} "
              f"(only the 4 corner slots are defined).", file=sys.stderr)
        return 1

    in_dir = Path(args.input).expanduser().resolve()
    out_dir = Path(args.out).expanduser().resolve() if args.out else in_dir
    if not in_dir.is_dir():
        print(f"ERROR: input folder not found: {in_dir}", file=sys.stderr)
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)

    # Map every photo already living in a "Foglio N" folder to that folder:
    # used to skip already-processed photos (default) or to rebuild their
    # pages (--overwrite).
    existing_folders: dict[str, Path] = {}
    if out_dir.is_dir():
        for entry in out_dir.iterdir():
            if entry.is_dir() and FOGLIO_RE.match(entry.name):
                for p in entry.iterdir():
                    if p.is_file():
                        existing_folders.setdefault(p.name, entry)

    # Collect candidate photos (non-recursive), filter unreadable files and
    # photos that are already processed.  Orientation is detected once here.
    candidates = sorted(
        (p for p in in_dir.iterdir()
         if p.is_file() and p.suffix.lower() in PHOTO_EXTENSIONS),
        key=lambda p: natural_key(p.name),
    )
    heic = [p for p in in_dir.iterdir()
            if p.is_file() and p.suffix.lower() in HEIC_EXTENSIONS
            and p.suffix.lower() not in PHOTO_EXTENSIONS]
    if heic:
        print(f"NOTE: {len(heic)} HEIC/HEIF photo(s) skipped "
              f"(install pillow-heif to include them).")

    photos: list[tuple[Path, bool]] = []
    already = []
    for p in candidates:
        if not args.overwrite and p.name in existing_folders:
            already.append(p)
            continue
        try:
            photos.append((p, photo_is_landscape(p)))   # also validates readability
        except Exception as exc:
            print(f"WARNING: skipping unreadable image {p.name}: {exc}")

    if already:
        print(f"NOTE: {len(already)} photo(s) already processed in a 'Foglio N' "
              f"folder, skipped (use --overwrite to include them again).")

    if not photos:
        if already:
            print("Nothing to do: every photo is already in a 'Foglio N' folder "
                  "(use --overwrite to rebuild all pages and regenerate stampe.pdf).")
            return 0
        print(f"ERROR: no readable photos found in {in_dir} "
              f"(extensions: {', '.join(sorted(PHOTO_EXTENSIONS))})", file=sys.stderr)
        return 1

    start = args.start if args.start is not None else next_free_foglio(out_dir)
    pages = [photos[i:i + args.per_page]
             for i in range(0, len(photos), args.per_page)]

    print(f"{len(photos)} photos -> {len(pages)} page(s)"
          + (f", first folder: '{out_dir / ('Foglio ' + str(start))}'"
             if not args.overwrite else ", rebuilding existing pages"))

    used_numbers: set[int] = set()

    def next_number() -> int:
        n = next_free_foglio(out_dir)
        while n in used_numbers:
            n += 1
        used_numbers.add(n)
        return n

    page_dests: list[list[Path]] = []
    for page in pages:
        first_photo = page[0][0]
        if args.overwrite and first_photo.name in existing_folders:
            folder = existing_folders[first_photo.name]   # rebuild this page
            action = "rebuilt"
        else:
            folder = out_dir / f"Foglio {next_number()}"
            action = "made"

        folder.mkdir(parents=True, exist_ok=True)
        dests = []
        for photo, _landscape in page:
            dest = folder / photo.name
            if args.move:
                if not dest.exists():
                    shutil.move(str(photo), str(dest))
            elif args.overwrite or not dest.exists():
                shutil.copy2(photo, dest)
            dests.append(dest)
        page_dests.append(dests)

        m = FOGLIO_RE.match(folder.name)
        number = int(m.group(1)) if m else next_number()
        svg_path = folder / f"foglio{number}.svg"
        build_svg(page, svg_path, args.rotate)
        print(f"{action:7s} {folder}  ({len(page)} photos, {svg_path.name})")

    if not args.no_pdf and pages:
        pdf_path = out_dir / "stampe.pdf"
        build_pdf(page_dests, pdf_path, args.rotate, args.dpi)
        print(f"made  {pdf_path}  ({len(pages)} page(s), {args.dpi} dpi)")

    print("done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
