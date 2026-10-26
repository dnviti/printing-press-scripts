#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mtg_custom_card.py
==================

Print-ready DUPLEX PDF for a custom Magic card (e.g. an MTGcardBuilder.com
export): page 1 = fronts, page 2 = the official Magic card back, both with
"NOT FOR SALE" on them.

What it does:

* FRONT: removes the credit line printed in the bottom black border
  (``NOT FOR SALE   MTGcardBuilder.com``) and writes ``NOT FOR SALE`` back,
  centred, at the same height and colour (``--front-text`` changes it, ``""``
  leaves the border empty, ``--keep-front-border`` skips the cleanup).
  Transparent rounded corners become black (the card's own border colour).
* BACK: the official card back (``--back IMAGE``; without it the standard
  back is downloaded from Scryfall) with ``NOT FOR SALE`` written in the
  bottom border (``--back-text``).
* PDF: A4 pages at ``--dpi`` (default 1200), ``--copies`` cards (default 9,
  a full 3x3 sheet) at 63.5 x 88.9 mm with the same generated ~1 mm bleed and
  cut lines as mtg_deck_images.py.  The back page mirrors the grid
  left-right around the A4 centre, so:

  - duplex printing with **long-edge flip** puts every back under its front;
  - printing the two pages on separate sheets (e.g. sticker paper, whose
    reverse is the liner) and sticking the back sheet, turned over along
    the long edge, onto the front sheet lines them up the same way.

  The PDF page is the WHOLE A4 sheet (not the printable area), so front and
  back are symmetric around the sheet centre: print at **100% / actual size**,
  never "fit to page".

Usage::

    python mtg_custom_card.py FRONT.png [--back BACK.png] [options]

Output (default next to FRONT): ``<front>-stampa.pdf`` plus the processed
``<front>-front.png`` / ``<front>-back.png`` for checking.
"""

from __future__ import annotations

import argparse
import io
import sys
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

import mtg_deck_images as mdi

# Official Magic card back (Scryfall card_back_id of every normal card),
# tried in order: lossless PNG, then the large JPG.
SCRYFALL_BACK_ID = "0aeebaf5-8c7d-4636-9e82-8c27447861f7"
BACK_URLS = [
    f"https://backs.scryfall.io/png/0/a/{SCRYFALL_BACK_ID}.png",
    f"https://backs.scryfall.io/large/0/a/{SCRYFALL_BACK_ID}.jpg",
]
A4_W_MM, A4_H_MM = 210.0, 297.0
DEFAULT_TEXT = "NOT FOR SALE"
# Serif fonts close to the Times used by MTGcardBuilder (first found wins)
SERIF_FONTS = [
    r"C:\Windows\Fonts\times.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSerif.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
    "/Library/Fonts/Times New Roman.ttf",
    "times.ttf",
]
SERIF_BOLD_FONTS = [
    r"C:\Windows\Fonts\timesbd.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSerifBold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
    "/Library/Fonts/Times New Roman Bold.ttf",
    "timesbd.ttf",
]


def load_font(candidates: list[str], size_px: int):
    for name in candidates:
        try:
            return ImageFont.truetype(name, size_px)
        except OSError:
            continue
    return ImageFont.load_default(size=size_px)


def draw_centered_caps(img: Image.Image, text: str, cap_top: int, cap_h: int,
                       fill, fonts: list[str]) -> None:
    """Draw `text` centred horizontally with its capitals spanning exactly
    rows cap_top..cap_top+cap_h (the font size is fitted to the cap height)."""
    draw = ImageDraw.Draw(img)
    size = cap_h
    for _ in range(4):                       # converge on the cap height
        font = load_font(fonts, size)
        box = draw.textbbox((0, 0), "H", font=font)
        size = max(4, round(size * cap_h / max(1, box[3] - box[1])))
    font = load_font(fonts, size)
    hbox = draw.textbbox((0, 0), "H", font=font)
    tbox = draw.textbbox((0, 0), text, font=font)
    x = (img.width - (tbox[2] - tbox[0])) // 2 - tbox[0]
    draw.text((x, cap_top - hbox[1]), text, font=font, fill=fill)


def flatten(img: Image.Image, bg=(0, 0, 0)) -> Image.Image:
    """RGBA -> RGB over `bg` (transparent rounded corners become black)."""
    img = img.convert("RGBA")
    out = Image.new("RGB", img.size, bg)
    out.paste(img, mask=img.getchannel("A"))
    return out


def clean_front(img: Image.Image, text: str) -> Image.Image:
    """Replace the credit line in the bottom black border with `text`.

    The credit line is found as the band of light pixels in the bottom 5% of
    the card; the band is painted with the border colour and `text` is drawn
    centred with the same cap height and colour as the original line."""
    img = img.copy()
    px = img.load()
    w, h = img.size
    x0, x1 = w // 10, w - w // 10            # stay clear of the corners
    light = lambda p: sum(p) > 300
    rows = [y for y in range(h - h // 20, h)
            if any(light(px[x, y]) for x in range(x0, x1))]
    if not rows:
        print("  [front] no credit line found in the bottom border: unchanged")
        return img
    # keep only the bottom-most contiguous band (the frame above is separate)
    band = [rows[-1]]
    for y in reversed(rows[:-1]):
        if band[-1] - y > 3:
            break
        band.append(y)
    top, bottom = min(band), max(band)
    lights = [px[x, y] for y in range(top, bottom + 1) for x in range(x0, x1)
              if light(px[x, y])]
    darks = [px[x, y] for y in range(top, bottom + 1) for x in range(x0, x1)
             if sum(px[x, y]) < 90]
    pick = lambda ps: tuple(sorted(c[k] for c in ps)[len(ps) // 2] for k in range(3))
    text_col = pick(lights) if lights else (230, 230, 230)
    border_col = pick(darks) if darks else (0, 0, 0)
    pad = max(2, (bottom - top) // 3)
    ImageDraw.Draw(img).rectangle([x0 - pad, top - pad, x1 + pad, bottom + pad],
                                  fill=border_col)
    if text:
        # caps of the original line: its height minus descenders (~20%)
        cap_h = round((bottom - top + 1) * 0.8)
        draw_centered_caps(img, text, top, cap_h, text_col, SERIF_FONTS)
    print(f"  [front] credit line rows {top}-{bottom} replaced with {text!r}")
    return img


def fetch_back() -> Image.Image:
    for url in BACK_URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": mdi.USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            print(f"  [back] official card back downloaded: {url}")
            return Image.open(io.BytesIO(data))
        except Exception as e:                # try the next one
            print(f"  [back] {url}: {e}")
    raise SystemExit("Card back download failed: pass a local image with --back")


def make_back(img: Image.Image, size: tuple[int, int], text: str) -> Image.Image:
    """Card back resized to the front's pixel size, `text` in the bottom
    border (light, bold serif, ~2.2% of the card height)."""
    small = img.width * 2 < size[0]
    img = flatten(img).resize(size, Image.LANCZOS)
    if small:                                # low-res back: soften the blur
        print(f"  [back] low-resolution back upscaled: use a "
              f"~745x1040 or larger image for a sharper print")
        img = img.filter(ImageFilter.UnsharpMask(radius=4, percent=80, threshold=2))
    if text:
        w, h = size
        cap_h = round(h * 0.016)
        # centred in the brown border under the DECKMASTER banner
        cap_top = round(h * 0.9655) - cap_h // 2
        draw_centered_caps(img, text, cap_top, cap_h, (236, 226, 200),
                           SERIF_BOLD_FONTS)
    return img


def write_pdf(front: Path, back: Path, out_pdf: Path, copies: int, dpi: int,
              bleed_mm: float, cut_lines: bool, label: str) -> None:
    """Two A4 pages (fronts, backs with the grid mirrored left-right).
    The raster is the whole A4 sheet, so the mirror axis is the sheet centre."""
    page_w, page_h, gap_mm, bleed_mm, _note = mdi.sheet_layout(0.0, bleed_mm)
    gap_px = round(gap_mm * dpi / 25.4)
    pages = []
    for paths, mirror, side in (([front] * copies, False, "FRONTE"),
                                ([back] * copies, True, "RETRO (lato lungo)")):
        jpeg, w, h = mdi._render_card_page(
            paths, dpi, page_w, page_h, gap_px, bleed_mm, cut_lines, mirror,
            header_left=f"{label} - {side}", header_right=None,
            footer="stampa al 100% / dimensione reale")
        pages.append((jpeg, w, h))
    pt = 72.0 / 25.4
    pw, ph = A4_W_MM * pt, A4_H_MM * pt
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>",
                         b"<< /Type /Pages /Kids [%s] /Count %d >>" % (
                             b" ".join(b"%d 0 R" % (3 + 3 * i) for i in range(len(pages))),
                             len(pages))]
    for i, (jpeg, w, h) in enumerate(pages):
        n = 3 + 3 * i
        content = b"q %.3f 0 0 %.3f 0 0 cm /Im0 Do Q" % (pw, ph)
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.3f %.3f] "
                    b"/Resources << /XObject << /Im0 %d 0 R >> >> /Contents %d 0 R >>"
                    % (pw, ph, n + 1, n + 2))
        objs.append(b"<< /Type /XObject /Subtype /Image /Width %d /Height %d "
                    b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode "
                    b"/Length %d >>\nstream\n%s\nendstream" % (w, h, len(jpeg), jpeg))
        objs.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
    with open(out_pdf, "wb") as f:
        f.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for k, body in enumerate(objs, start=1):
            offsets.append(f.tell())
            f.write(b"%d 0 obj\n%s\nendobj\n" % (k, body))
        xref = f.tell()
        f.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
        for off in offsets:
            f.write(b"%010d 00000 n \n" % off)
        f.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
                % (len(objs) + 1, xref))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Duplex print PDF (fronts + official back, NOT FOR SALE) "
                    "for a custom MTG card.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("front", type=Path, help="card front image (full card, e.g. 1500x2100 PNG)")
    ap.add_argument("--back", type=Path, default=None,
                    help="card back image (default: official back from Scryfall)")
    ap.add_argument("--out", type=Path, default=None,
                    help="output PDF (default: <front>-stampa.pdf next to the front)")
    ap.add_argument("--front-text", default=DEFAULT_TEXT,
                    help="text written in the front bottom border in place of the credit line")
    ap.add_argument("--keep-front-border", action="store_true",
                    help="do not touch the front's bottom border")
    ap.add_argument("--back-text", default=DEFAULT_TEXT,
                    help="text written in the back bottom border ('' = none)")
    ap.add_argument("--copies", type=int, default=9, choices=range(1, 10),
                    metavar="1-9", help="cards on the sheet")
    ap.add_argument("--dpi", type=int, default=mdi.DEFAULT_DPI, help="PDF resolution")
    ap.add_argument("--bleed", type=float, default=mdi.BLEED_MM,
                    help="generated bleed ring around every card (mm)")
    ap.add_argument("--no-cut-lines", action="store_true", help="no cut lines")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    front_src = args.front
    stem = front_src.with_suffix("")
    out_pdf = args.out or Path(f"{stem}-stampa.pdf")
    front_png, back_png = Path(f"{stem}-front.png"), Path(f"{stem}-back.png")

    front = flatten(Image.open(front_src))
    if not args.keep_front_border:
        front = clean_front(front, args.front_text)
    front.save(front_png)

    back_src = Image.open(args.back) if args.back else fetch_back()
    back = make_back(back_src, front.size, args.back_text)
    back.save(back_png)

    write_pdf(front_png, back_png, out_pdf, args.copies, args.dpi, args.bleed,
              not args.no_cut_lines, front_src.stem)
    print(f"PDF: {out_pdf}  (A4, page 1 fronts, page 2 backs mirrored; "
          f"duplex long-edge flip, print at 100%)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
