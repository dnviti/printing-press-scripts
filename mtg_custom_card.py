#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mtg_custom_card.py
==================

Prepare a custom Magic card (e.g. an MTGcardBuilder.com export) for
printing with its official back, then build the PDF with the official
mtg_deck_images.py pipeline (same sheets, bleed, cut lines and price).

* FRONT: removes the credit line printed in the bottom black border
  (``NOT FOR SALE   MTGcardBuilder.com``) and writes ``NOT FOR SALE`` back,
  centred, at the same height and colour (``--front-text`` changes it, ``""``
  leaves the border empty, ``--keep-front-border`` skips the cleanup).
  Transparent rounded corners become black (the card's own border colour).
* BACK: the official card back (``--back IMAGE``; without it the standard
  back is downloaded from Scryfall) with ``NOT FOR SALE`` written in the
  bottom border (``--back-text``).
* DECK: writes ``<front>-deck.txt`` with the line
  ``<copies> <front>-front.png // <front>-back.png`` (a local double-faced
  card) and runs mtg_deck_images.py on it: the result is
  ``<front>-deck_images/stampe-dfc.pdf`` — all fronts sheets, then all
  backs sheets with the grid mirrored left-right (the backs sheet, turned
  over along the long edge and glued under its fronts sheet, lines every
  back up; ``--duplex`` alternates the sheets for duplex printing), priced
  as 2 prints per card.  ``--copies`` is rounded up to full 9-card sheets
  (``--no-fill`` keeps it exact); ``--holo`` (passed on) doubles the price
  of the holographic fronts (``--holo-backs``: backs too).

Usage::

    python mtg_custom_card.py FRONT.png [--back BACK.png] [--copies 65] [--holo]
                              [any mtg_deck_images.py option, e.g. --no-upscale]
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
    small = img.width * 3 < size[0]
    img = flatten(img).resize(size, Image.LANCZOS)
    if small:                                # low-res back: soften the blur
        print(f"  [back] low-resolution back upscaled: use a "
              f"~745x1040 or larger image for a sharper print")
        img = img.filter(ImageFilter.UnsharpMask(radius=4, percent=80, threshold=2))
    if text:
        w, h = size
        cap_h = round(h * 0.016)
        # centred in the outer black border, under the gold frame
        cap_top = round(h * 0.982) - cap_h // 2
        draw_centered_caps(img, text, cap_top, cap_h, (236, 226, 200),
                           SERIF_BOLD_FONTS)
    return img


def parse_args(argv: list[str] | None = None) -> tuple[argparse.Namespace, list[str]]:
    """Own options; everything else is passed on to mtg_deck_images.py."""
    ap = argparse.ArgumentParser(
        description="Custom MTG card + official back (NOT FOR SALE) printed "
                    "through mtg_deck_images.py; unknown options are passed on.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("front", type=Path, help="card front image (full card, e.g. 1500x2100 PNG)")
    ap.add_argument("--back", type=Path, default=None,
                    help="card back image (default: official back from Scryfall)")
    ap.add_argument("--front-text", default=DEFAULT_TEXT,
                    help="text written in the front bottom border in place of the credit line")
    ap.add_argument("--keep-front-border", action="store_true",
                    help="do not touch the front's bottom border")
    ap.add_argument("--back-text", default=DEFAULT_TEXT,
                    help="text written in the back bottom border ('' = none)")
    ap.add_argument("--copies", type=int, default=9,
                    help="cards to print (each = 2 prints); rounded UP to full "
                         "9-card sheets unless --no-fill")
    ap.add_argument("--no-fill", action="store_true",
                    help="print exactly --copies, even if the last sheet is not full")
    return ap.parse_known_args(argv)


def main(argv: list[str] | None = None) -> int:
    args, passthrough = parse_args(argv)
    front_src = args.front
    stem = front_src.with_suffix("")
    front_png, back_png = Path(f"{stem}-front.png"), Path(f"{stem}-back.png")
    deck = Path(f"{stem}-deck.txt")

    front = flatten(Image.open(front_src))
    if not args.keep_front_border:
        front = clean_front(front, args.front_text)
    front.save(front_png)

    back_src = Image.open(args.back) if args.back else fetch_back()
    back = make_back(back_src, front.size, args.back_text)
    back.save(back_png)

    copies = max(1, args.copies)
    if not args.no_fill:                     # never leave a half-empty sheet
        per = mdi.CARDS_PER_PAGE
        copies = -(-copies // per) * per
        if copies != args.copies:
            print(f"Copies: {args.copies} -> {copies} (full sheets of {per})")
    deck.write_text(f"{copies} {front_png.name} // {back_png.name}\n",
                    encoding="utf-8")
    print(f"Deck: {deck} -> mtg_deck_images.py")
    return mdi.main([str(deck), *passthrough])


if __name__ == "__main__":
    sys.exit(main())
