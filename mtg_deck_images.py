#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mtg_deck_images.py
==================

Read an mtgprint-format deck list (.txt), download the card images from
Scryfall, and upscale them with the locally installed Upscayl CLI
(upscayl-bin.exe — the Real-ESRGAN ncnn-vulkan backend shipped with Upscayl).

Deck list format — one card per line::

    <quantity> <card name> (<set code>) <collector number>

    1 Adrix and Nev, Twincasters (mkc) 198
    1 Ape (tm3c) 14
    1 Mana Breach (plst) EXO-38
    1 Tam, Observant Sequencer // Deep Sight (sos) 237

Tokens use their Scryfall token set codes (``tm3c`` = M3C tokens) and "The
List" printings use non-numeric collector numbers (``EXO-38``): both resolve
directly against the Scryfall API.  Adventure/split cards have a single
combined card image; true double-faced cards produce one file per face
(``_front`` / ``_back`` suffix).

Instead of an mtgprint card line a deck may name a LOCAL image file — a card
design already on this machine (PNG/JPG/WebP/BMP/...), so nothing is
downloaded::

    9 C:\\Users\\me\\designs\\teto-angel.png   # 9 instances of that image
    C:\\Users\\me\\designs\\teto-angel.png     # a bare path = 1 instance
    9 black-fra-front.png // black-fra-back.png  # local double-faced card

The path is tried as given, then relative to the deck file, then the current
directory.  The quantity works like a card's quantity — every instance goes
on the sheets and counts as 1 print in the price.  Local artwork is treated
as a normal single-face card: if it is already near the card size at
``--dpi`` (~3000x4200 px at the default 1200 dpi) it is used as-is; smaller
images are converted to PNG and sent through the same Upscayl batch as the
downloaded cards.  ``front // back`` names a local DOUBLE-FACED card (e.g.
a custom card with its own back): it goes to stampe-dfc.pdf like the
Scryfall double-faced cards and counts as 2 prints.

Output layout (``--out DIR``, default ``<deck>_images`` next to the deck)::

    DIR/images/000_Adrix and Nev, Twincasters.png    original 744x1040 PNG
    DIR/upscaled/000_Adrix and Nev, Twincasters.png  Upscayl output (4x)
    DIR/stampe.pdf                                   normal cards, 9 per sheet, 1200 dpi
    DIR/stampe-dfc.pdf                               double-faced cards (front/back sheets)
    DIR/errors.log                                   every card/download error, timestamped

The PDF ("stampe.pdf") contains every INSTANCE of every NORMAL card in the
deck list (deck line x quantity, so repeated cards and qty > 1 are all
included), 9 per sheet (3x3 grid).  The page is the printer's printable area
(A4 minus the automatic border margin, ``--printer-margin``, 4 mm by default)
and every card is drawn at exactly 63.5 x 88.9 mm, so the cards come out at
the correct size regardless of the driver's margins/scaling — print at
100% / actual size.  Around every card a generated ~1 mm bleed ring is drawn:
the card's own edge colours are mirrored outward, so cutting errors at the
card edge never show paper white.  Solid black cut lines (0.25 mm) run in the
empty space between and around the cards — never over a card — and extend to
the page borders.  Page labels are SPLIT so they never cross the cut lines:
the source deck file sits top-left, the page number (x/y) top-right, and the
print price for that PDF at the bottom.

Double-faced cards get their OWN PDF ("stampe-dfc.pdf") with dedicated
complementary sheets: all fronts on one group of sheets, all backs on a
matching group (``--duplex`` alternates them instead: front, back, front,
back, ... for duplex printing).  The back sheets mirror the GRID left-right (back position 3
<-> front position 1, etc.) while keeping the images straight, so when the
back sheet is turned over and glued under the front sheet every back lines up
with its own front and reads correctly.

Downloads/upscaling need only the Python standard library; the PDF step
additionally needs Pillow (``pip install pillow``).

Re-run safe: images already downloaded are skipped and only the still-missing
upscaled images are sent to Upscayl (``--force`` redoes everything).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
SCRYFALL_API = "https://api.scryfall.com"
USER_AGENT = "mtg-deck-images/1.0 (local deck-printing helper)"
REQUEST_DELAY = 0.12          # ~8.3 req/s, under Scryfall's 10 req/s limit
MAX_WORKERS = 6               # parallel image downloads
MAX_RETRIES = 3               # API request retries (with backoff)

# Where upscayl-bin.exe usually lives (checked in order, then PATH)
UPSCAYL_CANDIDATES = [
    r"C:\Program Files\Upscayl\resources\bin\upscayl-bin.exe",
    r"C:\Program Files (x86)\Upscayl\resources\bin\upscayl-bin.exe",
    r"%LOCALAPPDATA%\Programs\upscayl\resources\bin\upscayl-bin.exe",
]
DEFAULT_MODEL = "ultramix-balanced-4x"   # bundled with Upscayl (see --model)
DEFAULT_SCALE = 4
ERROR_LOG_NAME = "errors.log"            # dedicated file for card/download errors

# --- cards PDF (9 cards per sheet, rasterized at the requested dpi) ---
SHEET_W_MM = 210.0                        # A4 sheet
SHEET_H_MM = 297.0
PRINTER_MARGIN_DEFAULT = 4.0              # automatic margin the printer adds on each border
CARD_W_MM = 63.5                         # MTG card size (always printed exactly)
CARD_H_MM = 88.9
CARDS_PER_PAGE = 9                       # 3x3 grid
BLEED_MM = 1.0                           # generated bleed ring around every card (--bleed)
MARK_WIDTH_MM = 0.25                      # cut-line thickness (half of the previous 0.5)
MARK_COLOR = (0, 0, 0)                    # black cut lines
DEFAULT_DPI = 1200
PRICE_PER_PRINT = 0.25                   # EUR per card print (DFC = 2 prints)
HOLO_PRICE_FACTOR = 2                    # holographic paper costs double (--holo)
FOOTER_SIZE_PT = 9                       # price footer text size (points)
FOOTER_COLOR = (110, 110, 110)           # grey footer text


def sheet_layout(printer_margin_mm: float, bleed_mm: float,
                 gap_override: float | None = None):
    """Page geometry that survives the printer's automatic border margins.

    The page is sized to the printer's printable area (A4 sheet minus the
    automatic margin on each of the 4 borders), so the cards are printed at
    exactly CARD_W_MM x CARD_H_MM whether the driver scales-to-fit or prints
    at actual size.  The gap shrinks as needed so the bleed rings of facing
    cards never touch.

    Returns (page_w_mm, page_h_mm, gap_mm, bleed_mm, note)."""
    page_w = SHEET_W_MM - 2 * printer_margin_mm
    page_h = SHEET_H_MM - 2 * printer_margin_mm
    note = (f"page {page_w:g} x {page_h:g} mm (A4 minus {printer_margin_mm:g} mm "
            f"printer margins), cards {CARD_W_MM:g} x {CARD_H_MM:g} mm, "
            f"print at 100% / actual size")
    if gap_override:
        return page_w, page_h, gap_override, bleed_mm, note
    # Room needed: two facing bleed rings + a small separation in every gap,
    # and the bleed + a small margin outside the outer cards.
    gap_mm = 2 * bleed_mm + 0.4
    need = 2 * gap_mm + 2 * (bleed_mm + 0.4)      # 2 gaps + 2 outer margins
    if 3 * CARD_W_MM + need > page_w:             # extremely tight page
        bleed_mm = max(0.2, (page_w - 3 * CARD_W_MM - 1.6) / 6.0)
        gap_mm = 2 * bleed_mm + 0.4
        note += f"; bleed reduced to {bleed_mm:g} mm to fit the margins"
    return page_w, page_h, gap_mm, bleed_mm, note

# ---------------------------------------------------------------------------
# Error logging (console + dedicated file)
# ---------------------------------------------------------------------------
_error_log: Path | None = None
_error_lock = threading.Lock()


def init_error_log(path: Path | None) -> None:
    """Choose where card/download errors are recorded; None = console only."""
    global _error_log
    _error_log = path
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"\n=== run {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")


def log_error(msg: str) -> None:
    """Print an error message and append it (timestamped) to errors.log."""
    print(msg)
    path = _error_log
    if path is None:
        return
    with _error_lock:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")

# <qty> <name> (<set>) <number> — set code may contain digits (2x2),
# collector numbers may be non-numeric (plst: EXO-38) or star-suffixed (276★).
LINE_RE = re.compile(
    r"^\s*(\d+)\s+(.*?)\s+\(([A-Za-z0-9]+)\)\s+([A-Za-z0-9\-★]+)\s*$"
)
# Local-image lines: "<qty> <path>" or a bare "<path>" (= 1 instance).
LOCAL_LINE_RE = re.compile(r"^\s*(?:(\d+)\s+)?(\S.*?)\s*$")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".jpe", ".webp", ".bmp", ".gif",
              ".tif", ".tiff")
INVALID_FS_CHARS = re.compile(r'[<>:"\\|?*]')
MULTI_SPACE = re.compile(r"\s+")


def _is_image_name(text: str) -> bool:
    """True when a deck-line tail looks like an image file name."""
    return text.lower().endswith(IMAGE_EXTS)

# ---------------------------------------------------------------------------
# Deck list parsing
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DeckEntry:
    qty: int
    name: str
    set_code: str
    number: str
    local: Path | None = None   # resolved path when the line names a local image
    local_back: Path | None = None  # back face of a local double-faced card

    @property
    def is_local(self) -> bool:
        return self.local is not None


def _find_image_file(raw: str, deck_dir: Path) -> Path | None:
    """Resolve a local image path from a deck line.

    The path is tried as written (after expanding environment variables and
    stripping surrounding quotes), then relative to the deck file's folder,
    then relative to the current working directory.  Returns an absolute path
    or None when no existing image file matches.
    """
    cand = Path(os.path.expandvars(raw.strip().strip('"')))
    tries = [cand]
    if not cand.is_absolute():
        tries += [deck_dir / cand, Path.cwd() / cand]
    for p in tries:
        try:
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                return p.resolve()
        except OSError:
            pass
    return None


def read_deck_list(path: Path) -> list[DeckEntry]:
    """Parse an mtgprint deck list, tolerating UTF-8 / UTF-16 / latin-1.

    Each line is either an mtgprint card (``<qty> <name> (<set>) <number>``)
    or a local-image line (``<qty> <path>``, or a bare ``<path>`` = 1)."""
    raw = path.read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        text = raw.decode("utf-16")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig")
    else:
        # latin-1 never fails; NUL bytes reveal UTF-16 without a BOM (pure-
        # ASCII UTF-16 decodes fine as UTF-8, so the check must come first).
        text = raw.decode("latin-1")
        if "\x00" in text:
            text = raw.decode("utf-16", errors="replace")
        else:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                pass  # keep the latin-1 fallback

    entries: list[DeckEntry] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = LINE_RE.match(line)
        if m:
            qty, name, set_code, number = m.groups()
            entries.append(DeckEntry(int(qty), name.strip(), set_code, number))
            continue
        # Local-image line?  (mtgprint lines always carry a quantity, so a
        # leading number is optional here and just sets the instance count.)
        m = LOCAL_LINE_RE.match(line)
        if m and "//" in m.group(2):
            # Local double-faced card: "<qty> front.png // back.png"
            qty_text, tail = m.groups()
            front_raw, back_raw = (t.strip() for t in tail.split("//", 1))
            front = _find_image_file(front_raw, path.parent)
            back = _find_image_file(back_raw, path.parent)
            if front is not None and back is not None:
                qty = int(qty_text) if qty_text else 1
                entries.append(DeckEntry(qty, tail.strip(), "local",
                                         f"{front}|{back}", front, back))
                continue
            if _is_image_name(front_raw) or _is_image_name(back_raw):
                missing = [r for r, p in ((front_raw, front), (back_raw, back))
                           if p is None]
                log_error(f"  [warn] line {lineno}: local image not found: "
                          f"{', '.join(repr(r) for r in missing)}")
                continue
        if m:
            qty_text, tail = m.groups()
            local = _find_image_file(tail, path.parent)
            if local is not None:
                qty = int(qty_text) if qty_text else 1
                entries.append(DeckEntry(qty, tail.strip(), "local",
                                         str(local), local))
                continue
            if _is_image_name(tail):
                log_error(f"  [warn] line {lineno}: local image not found: "
                          f"{tail.strip()!r}")
                continue
        log_error(f"  [warn] line {lineno}: cannot parse: {line!r}")
    return entries


def sanitize(name: str) -> str:
    """Turn a card name into a safe, readable file name."""
    s = name.replace("//", "-").replace("/", "-")
    s = INVALID_FS_CHARS.sub("", s)
    s = MULTI_SPACE.sub(" ", s).strip(" .")
    return s[:100] or "card"


# ---------------------------------------------------------------------------
# Scryfall API
# ---------------------------------------------------------------------------
_request_lock = threading.Lock()
_last_request = 0.0


def _throttle() -> None:
    """Keep requests below Scryfall's rate limit (global across threads)."""
    global _last_request
    with _request_lock:
        now = time.monotonic()
        wait = REQUEST_DELAY - (now - _last_request)
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def _headers() -> dict[str, str]:
    return {"User-Agent": USER_AGENT, "Accept": "*/*"}


def api_get(url: str) -> dict | None:
    """GET a Scryfall JSON endpoint; None on 404 or after retries."""
    for attempt in range(MAX_RETRIES):
        _throttle()
        req = urllib.request.Request(url, headers=_headers())
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8")
            try:
                return json.loads(body)
            except ValueError:                       # truncated / non-JSON body
                raise urllib.error.URLError("invalid JSON from Scryfall")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code == 429:
                retry = e.headers.get("Retry-After")
                try:
                    delay = float(retry) if retry else 0.0
                except ValueError:      # Retry-After may be an HTTP date
                    delay = 0.0
                time.sleep(delay or 2.0 * (attempt + 1))
            elif e.code >= 500:
                time.sleep(2.0 * (attempt + 1))
            else:
                return None  # 400 etc.: not retryable
        except (urllib.error.URLError, TimeoutError, OSError):
            time.sleep(2.0 * (attempt + 1))
    log_error(f"  [error] request failed after {MAX_RETRIES} tries: {url}")
    return None


def resolve_card(entry: DeckEntry) -> dict | None:
    """Resolve a deck line to a Scryfall card object.

    Primary: exact set+collector-number lookup (covers tokens and non-numeric
    numbers).  Fallback on 404: token-aware name search when the set code
    looks like a token set (leading 't'), otherwise a fuzzy name lookup.
    """
    url = (f"{SCRYFALL_API}/cards/"
           f"{urllib.parse.quote(entry.set_code)}/{urllib.parse.quote(entry.number)}")
    card = api_get(url)
    if card:
        return card
    # Fallback 1: fuzzy name search.  Tried FIRST because real set codes also
    # start with 't' (TMP/TOR/TSP/TPR are not token sets) and fuzzy lookup
    # already resolves token names too.
    q = urllib.parse.urlencode({"fuzzy": entry.name})
    card = api_get(f"{SCRYFALL_API}/cards/named?{q}")
    if card:
        return card
    # Fallback 2: token-specific search, only for token set codes (leading 't').
    if entry.set_code.lower().startswith("t"):
        q = urllib.parse.urlencode({"q": f't:token "{entry.name}"', "unique": "cards"})
        data = api_get(f"{SCRYFALL_API}/cards/search?{q}")
        if data and data.get("data"):
            return data["data"][0]
    return None


def _best_image(image_uris: dict) -> str | None:
    """Prefer the lossless PNG (744x1040), fall back to the 'large' JPG."""
    return image_uris.get("png") or image_uris.get("large")


def _image_ext(url: str) -> str:
    """File extension for a Scryfall image URL ('png' variant vs JPG 'large')."""
    return ".png" if url.split("?", 1)[0].endswith(".png") else ".jpg"


def card_image_jobs(card: dict, index: int, width: int, faces: str) -> list[tuple[str, str]]:
    """Return [(file_name, image_url), ...] for one resolved card.

    Cards with a card-level image (normal, adventure/split, saga, token) use
    that single combined image; cards without one (transform/modal DFCs) get
    one file per face.
    """
    base = f"{index:0{width}d}_{sanitize(card['name'])}"
    if card.get("image_uris"):
        url = _best_image(card["image_uris"])
        return [(f"{base}{_image_ext(url)}", url)] if url else []
    jobs: list[tuple[str, str]] = []
    for i, face in enumerate(card.get("card_faces") or []):
        if faces == "front" and i > 0:
            break
        url = _best_image(face.get("image_uris") or {})
        if url:
            label = "front" if i == 0 else "back"
            jobs.append((f"{base}_{label}{_image_ext(url)}", url))
        else:
            label = "front" if i == 0 else "back"
            log_error(f"  [warn] no image for {card['name']} ({label} face)")
    return jobs


def download_one(job: tuple[str, str, Path], force: bool) -> bool:
    """Download one image atomically; True on success (or already present).

    Downloads to a '.part' temp file and renames it into place only after a
    complete body is received, so an interrupted/crashed run can never leave a
    truncated file that a later run would accept as valid.
    """
    fname, url, dest_dir = job
    dest = dest_dir / fname
    part = dest_dir / (fname + ".part")
    part.unlink(missing_ok=True)          # clear a stale partial file
    if not force and dest.is_file():
        print(f"  skip  {fname} (already present)")
        return True
    for attempt in range(MAX_RETRIES):
        _throttle()
        req = urllib.request.Request(url, headers=_headers())
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, open(part, "wb") as fh:
                shutil.copyfileobj(resp, fh, length=1024 * 256)
            os.replace(part, dest)        # only complete files become visible
            print(f"  ok    {fname} ({dest.stat().st_size // 1024} KB)")
            return True
        except Exception as e:            # incl. truncated bodies (IncompleteRead)
            part.unlink(missing_ok=True)
            if attempt == MAX_RETRIES - 1 or (
                isinstance(e, urllib.error.HTTPError) and e.code < 500
            ):
                log_error(f"  fail  {fname}: {e}")
                return False
            time.sleep(2.0 * (attempt + 1))
    return False


# ---------------------------------------------------------------------------
# Upscayl
# ---------------------------------------------------------------------------
def find_upscayl() -> Path | None:
    """Locate upscayl-bin.exe (env var, common install paths, then PATH)."""
    env = os.environ.get("UPSCAYL_BIN")
    if env:
        p = Path(env)
        if p.is_file():
            return p
    for cand in UPSCAYL_CANDIDATES:
        p = Path(os.path.expandvars(cand))
        if p.is_file():
            return p
    for name in ("upscayl-bin", "upscayl"):
        p = shutil.which(name)
        if p:
            return Path(p)
    return None


def find_models_dir(bin_path: Path) -> Path | None:
    """The CLI looks for models relative to its own location; probe parents."""
    for parent in (bin_path.parent, bin_path.parent.parent, bin_path.parent.parent.parent):
        cand = parent / "models"
        if cand.is_dir():
            return cand
    return None


def upscale(images_dir: Path, upscaled_dir: Path, bin_path: Path, models_dir: Path,
            model: str, scale: int, force: bool,
            exclude: set[str] | None = None) -> int:
    """Batch-upscale the images with upscayl-bin, incrementally.

    Files in `exclude` (names of local images already at print resolution)
    are never sent to Upscayl.  Returns the number of images Upscayl failed
    to produce (0 = all good).
    """
    upscaled_dir.mkdir(parents=True, exist_ok=True)
    todo = [p for p in sorted(images_dir.glob("*.png"))
            if (force or not (upscaled_dir / p.name).is_file())
            and (not exclude or p.name not in exclude)]
    if not todo:
        if exclude and not any(p.name not in exclude
                               for p in images_dir.glob("*.png")):
            print("Nothing to upscale: local artwork is already at print "
                  "resolution (no downloaded cards below size).")
        else:
            print("Nothing to upscale: every image already has an upscaled copy.")
        return 0

    root = upscaled_dir.parent
    for stale in root.glob(".pending-*"):     # recover leftovers from killed runs
        shutil.rmtree(stale, ignore_errors=True)
    pending = root / f".pending-{os.getpid()}"   # unique per run: no cross-run races
    out_dir = pending / "out"
    pending.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    for img in todo:
        shutil.copy2(img, pending / img.name)

    log_path = root / "upscayl.log"
    cmd = [str(bin_path), "-i", str(pending), "-o", str(out_dir),
           "-m", str(models_dir), "-n", model, "-s", str(scale), "-f", "png"]
    print(f"Upscaling {len(todo)} image(s) with {model} x{scale} ...")
    print("  " + " ".join(cmd))
    with open(log_path, "w", encoding="utf-8") as log:
        proc = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT)
    if proc.returncode != 0:
        log_error(f"upscayl failed (exit {proc.returncode}) — see {log_path}")
        shutil.rmtree(pending, ignore_errors=True)
        return len(todo)   # every pending image is missing

    moved = missing = 0
    for img in todo:
        src = out_dir / img.name
        if src.is_file():
            shutil.move(str(src), upscaled_dir / img.name)
            moved += 1
        else:
            missing += 1
            log_error(f"  [warn] no upscaled output for {img.name}")
    shutil.rmtree(pending, ignore_errors=True)
    tail = f" ({missing} missing)" if missing else ""
    print(f"Upscaled {moved} image(s) -> {upscaled_dir}{tail}")
    return missing


# ---------------------------------------------------------------------------
# Cards PDF (9 cards per A4 sheet, rasterized at the requested dpi)
# ---------------------------------------------------------------------------
try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except ImportError:  # pragma: no cover
    HAS_PIL = False


# ---------------------------------------------------------------------------
# Local-image deck lines (no Scryfall download: the art is already on disk)
# ---------------------------------------------------------------------------
FINAL_MIN_RATIO = 0.85   # local art within 85% of the card size at --dpi is final


def png_size(path: Path) -> tuple[int, int] | None:
    """(width, height) of a PNG straight from its header — no Pillow needed."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(24)
    except OSError:
        return None
    if (len(head) == 24 and head[:8] == b"\x89PNG\r\n\x1a\n"
            and head[12:16] == b"IHDR"):
        w, h = struct.unpack(">II", head[16:24])
        return w, h
    return None


def image_size(path: Path) -> tuple[int, int] | None:
    """Pixel size of a local image (PNG via header; other formats need Pillow)."""
    size = png_size(path)
    if size is not None:
        return size
    if HAS_PIL:
        try:
            with Image.open(path) as im:
                return im.size
        except Exception:
            return None
    return None


def local_is_final(size: tuple[int, int], dpi: int) -> bool:
    """True when a local image is already at/near the printed card size.

    The card is CARD_W_MM x CARD_H_MM on paper; at `dpi` that is
    CARD_W_MM*dpi/25.4 x CARD_H_MM*dpi/25.4 px (3000x4200 at 1200 dpi).  Art
    reaching >= FINAL_MIN_RATIO of that in BOTH axes is used as-is — like the
    4x-upscaled Scryfall cards (2976x4160), it needs no Upscayl pass."""
    tw = CARD_W_MM * dpi / 25.4
    th = CARD_H_MM * dpi / 25.4
    w, h = size
    return w >= FINAL_MIN_RATIO * tw and h >= FINAL_MIN_RATIO * th


def stage_local(entry: DeckEntry, idx: int, width: int, dpi: int, scale: int,
                images_dir: Path, force: bool,
                back: bool = False) -> tuple[str, str, str] | None:
    """Stage one local image into the images dir for the print pipeline.

    * "final" art (already at print resolution for `dpi`) is copied as-is and
      is never sent to Upscayl (its file name goes into the caller's exclude
      set);
    * smaller images are copied (PNG) or converted to PNG (Pillow) so the
      shared Upscayl batch can upscale them like downloaded cards.

    `back` stages the back face of a local double-faced card instead of the
    front (file name suffixed ``_back``, like the downloaded DFC faces).

    Returns (file_name, "final"|"upscale", console note), or None on a
    problem that was already logged.
    """
    src = entry.local_back if back else entry.local
    assert src is not None
    base = f"{idx:0{width}d}_{sanitize(src.stem)}" + ("_back" if back else "")
    size = image_size(src)
    final = size is not None and local_is_final(size, dpi)
    dim = f"{size[0]}x{size[1]}" if size else "?"
    qty = f" x{entry.qty}" if entry.qty > 1 else ""

    if final:
        ext = src.suffix.lower() if src.suffix.lower() in IMAGE_EXTS else ".png"
        fname = base + ext
        dest = images_dir / fname
        if not force and dest.is_file():
            note = f"  skip  local {src.name} -> {fname} (already staged)"
            return fname, "final", note
        shutil.copy2(src, dest)
        note = (f"  ok    local {src.name} -> {fname} ({dim}, final — "
                f"no Upscayl){qty}")
        return fname, "final", note

    # Below print resolution: stage a PNG for the shared Upscayl batch.
    fname = base + ".png"
    dest = images_dir / fname
    if not force and dest.is_file():
        note = f"  skip  local {src.name} -> {fname} (already staged)"
        return fname, "upscale", note
    try:
        if src.suffix.lower() == ".png":
            shutil.copy2(src, dest)          # already lossless PNG — plain copy
        else:
            if not HAS_PIL:
                log_error(f"  [warn] local image {src} is not PNG and Pillow is "
                          f"not installed — cannot convert it for Upscayl "
                          f"(pip install pillow)")
                return None
            with Image.open(src) as im:
                im.convert("RGB").save(dest, "PNG")
    except Exception as e:
        log_error(f"  [warn] local image {src} could not be staged: {e}")
        return None
    note = (f"  ok    local {src.name} -> {fname} ({dim}, below print size — "
            f"Upscayl x{scale}){qty}")
    return fname, "upscale", note


def natural_key(name: str):
    """Sort '10_x.png' after '9_x.png' (natural order)."""
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", name)]


def _paste_bleed(canvas, img, x0, y0, cw, ch, b):
    """Generate the ~1mm bleed ring around a card by mirroring the card's own
    edge rows/columns outward (corners: both axes).  The card image itself is
    never cropped or stretched — only a generated ring is added around it, so
    a cutting error of up to `b` px at the card edge never shows paper white."""
    if b <= 0:
        return
    x1, y1 = x0 + cw, y0 + ch
    flip_v, flip_h = Image.FLIP_TOP_BOTTOM, Image.FLIP_LEFT_RIGHT
    # side bands
    canvas.paste(img.crop((0, 0, cw, b)).transpose(flip_v), (x0, y0 - b))        # top
    canvas.paste(img.crop((0, ch - b, cw, ch)).transpose(flip_v), (x0, y1))      # bottom
    canvas.paste(img.crop((0, 0, b, ch)).transpose(flip_h), (x0 - b, y0))        # left
    canvas.paste(img.crop((cw - b, 0, cw, ch)).transpose(flip_h), (x1, y0))      # right
    # corner squares (mirror both axes = rotate 180)
    canvas.paste(img.crop((0, 0, b, b)).transpose(Image.ROTATE_180), (x0 - b, y0 - b))
    canvas.paste(img.crop((cw - b, 0, cw, b)).transpose(Image.ROTATE_180), (x1, y0 - b))
    canvas.paste(img.crop((0, ch - b, b, ch)).transpose(Image.ROTATE_180), (x0 - b, y1))
    canvas.paste(img.crop((cw - b, ch - b, cw, ch)).transpose(Image.ROTATE_180), (x1, y1))


def _render_card_page(cards: list[Path], dpi: int, page_w_mm: float, page_h_mm: float,
                      gap_px: int, bleed_mm: float, cut_marks: bool,
                      mirror_positions: bool = False, header_left: str | None = None,
                      header_right: str | None = None, footer: str | None = None):
    """Raster one page (printable area at `dpi`, 3x3 grid) as JPEG bytes.

    Each card gets a generated bleed ring around it (an extension of the card's
    own edge colours).  When `cut_marks` is set, dashed cut lines run along
    every card edge and extend to the page borders (thick, full-length guides).
    `mirror_positions` mirrors the GRID left-right (col -> 2-col) while
    keeping the images straight: used for the DFC back sheets, so that when the
    back sheet is turned over and glued under the front sheet every back lands
    exactly under its own front (back pos 3 <-> front pos 1, etc.).
    `header` (source deck file + print price + page x/y) is drawn centred in
    the top margin of the page.  Returns (jpeg_bytes, page_w_px, page_h_px)."""
    to_px = lambda mm: round(mm * dpi / 25.4)
    page_w, page_h = to_px(page_w_mm), to_px(page_h_mm)
    card_w, card_h = to_px(CARD_W_MM), to_px(CARD_H_MM)
    grid_w = 3 * card_w + 2 * gap_px
    grid_h = 3 * card_h + 2 * gap_px
    margin_x = (page_w - grid_w) // 2
    margin_y = (page_h - grid_h) // 2
    bleed_px = to_px(bleed_mm)

    canvas = Image.new("RGB", (page_w, page_h), "white")
    draw = ImageDraw.Draw(canvas)
    for i, path in enumerate(cards):
        col, row = i % 3, i // 3
        if mirror_positions:
            col = 2 - col                  # horizontal mirror of the grid
        x0 = margin_x + col * (card_w + gap_px)
        y0 = margin_y + row * (card_h + gap_px)
        with Image.open(path) as img:
            img = img.convert("RGB")
            if img.size != (card_w, card_h):
                img = img.resize((card_w, card_h), Image.LANCZOS)
            _paste_bleed(canvas, img, x0, y0, card_w, card_h, bleed_px)
            canvas.paste(img, (x0, y0))
    if cut_marks:
        # SOLID cut lines centred in the empty space between/around the cards
        # (gap centres and outer margins), never over a card, extending to the
        # page borders.
        width = max(1, to_px(MARK_WIDTH_MM))
        half_gap = gap_px // 2
        for j in range(4):
            x = margin_x + j * (card_w + gap_px) - half_gap
            draw.line([(x, 0), (x, page_h)], fill=MARK_COLOR, width=width)
            y = margin_y + j * (card_h + gap_px) - half_gap
            draw.line([(0, y), (page_w, y)], fill=MARK_COLOR, width=width)
    if header_left or header_right or footer:
        # Labels are SPLIT and placed in the margins so they never intersect
        # the cut lines: deck file top-left, page x/y top-right, price at the
        # bottom.  Vertically they stay above/below the horizontal cut lines;
        # horizontally they keep clear of the vertical cut lines (the outer
        # frame line is at `outer`, with a 3 mm padding).
        try:
            font = ImageFont.load_default(size=round(FOOTER_SIZE_PT * dpi / 72.0))
        except Exception:                  # very old Pillow: tiny built-in font
            font = ImageFont.load_default()
        pad = to_px(3.0)
        outer = margin_x - gap_px // 2
        if header_left or header_right:
            box = draw.textbbox((0, 0), header_left or header_right, font=font)
            th = box[3] - box[1]
            y = margin_y // 4 - th // 2 - box[1]
            if header_left:
                draw.text((outer + pad, y), header_left, font=font, fill=FOOTER_COLOR)
            if header_right:
                boxr = draw.textbbox((0, 0), header_right, font=font)
                tw = boxr[2] - boxr[0]
                draw.text((page_w - outer - pad - tw, y), header_right,
                          font=font, fill=FOOTER_COLOR)
        if footer:
            box = draw.textbbox((0, 0), footer, font=font)
            tw, th = box[2] - box[0], box[3] - box[1]
            x = (page_w - tw) // 2 - box[0]
            y = page_h - margin_y // 4 - th // 2 - box[1]
            draw.text((x, y), footer, font=font, fill=FOOTER_COLOR)
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=95)
    canvas.close()
    return buf.getvalue(), page_w, page_h


def _write_pdf(pages: list[tuple[list[Path], bool]], out_pdf: Path, dpi: int,
               page_w_mm: float, page_h_mm: float, gap_mm: float, bleed_mm: float,
               cut_marks: bool, deck_name: str | None = None,
               price_text: str | None = None) -> int:
    """Write one multi-page PDF (each page a raster of the printable area).

    Labels are split across header/footer: deck file top-left, page x/y
    top-right, price at the bottom — never intersecting the cut lines."""
    gap_px = round(gap_mm * dpi / 25.4)
    mm_to_pt = 72.0 / 25.4
    page_w_pt, page_h_pt = page_w_mm * mm_to_pt, page_h_mm * mm_to_pt
    n = len(pages)
    n_objects = 3 * n + 2                    # catalog, pages tree, then 3 per page
    page_obj = lambda i: 3 + 3 * i
    image_obj = lambda i: 4 + 3 * i
    contents_obj = lambda i: 5 + 3 * i

    with open(out_pdf, "wb") as f:
        f.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0] * (n_objects + 1)      # indices 0..n_objects (0 = free entry)

        offsets[1] = f.tell()
        f.write(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
        kids = b" ".join(b"%d 0 R" % page_obj(i) for i in range(n))
        offsets[2] = f.tell()
        f.write(b"2 0 obj\n<< /Type /Pages /Kids [%s] /Count %d >>\nendobj\n" % (kids, n))

        for i, (page, mirror_positions) in enumerate(pages):
            page_no = f"{i + 1}/{n}"
            jpeg, w, h = _render_card_page(page, dpi, page_w_mm, page_h_mm, gap_px,
                                           bleed_mm, cut_marks, mirror_positions,
                                           deck_name, page_no, price_text)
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
    return n


def build_cards_pdf(src_dir: Path, out_pdf: Path, dpi: int,
                    printer_margin_mm: float, bleed_mm: float, cut_marks: bool,
                    normal: list[str], dfc_pairs: list[tuple[str, str]],
                    price: float, deck_name: str,
                    gap_override: float | None = None,
                    fallback_dir: Path | None = None,
                    back_price: float | None = None,
                    duplex: bool = False,
                    price_label: bool = True) -> tuple[int, int]:
    """Write the two print PDFs from the instance manifest.

    The page is the printer's printable area (A4 minus the automatic border
    margins), so the cards always print at exactly CARD_W_MM x CARD_H_MM
    regardless of the driver's margin/scaling behaviour.

    * `out_pdf` (stampe.pdf): every NORMAL card instance, 9 per sheet.
    * `<out_pdf stem>-dfc.pdf` (stampe-dfc.pdf): the double-faced cards on
      dedicated complementary sheets — all fronts, then all backs (with
      `duplex` each fronts sheet is followed by its backs sheet), the backs
      with the grid
      mirrored left-right (back pos 3 <-> front pos 1) and the images straight,
      so turning the back sheet over and gluing it under the front sheet lines
      every back up with its own front.  The fronts are priced at `price`
      per print, the backs at `back_price` (default: `price`).

    Both get the generated bleed ring and the dashed sharp corner marks.
    `fallback_dir` is searched when a manifest file is missing from `src_dir`
    (used so local images staged only in images/ still resolve when the rest
    of the deck is built from the upscaled/ directory).
    Returns (normal_pages, dfc_pages).
    """
    page_w_mm, page_h_mm, gap_mm, bleed_mm, note = \
        sheet_layout(printer_margin_mm, bleed_mm, gap_override)
    print(f"Layout: {note}")

    def _resolve(fname: str) -> Path | None:
        p = src_dir / fname
        if p.is_file():
            return p
        if fallback_dir is not None:      # e.g. local images in images/
            q = fallback_dir / fname
            if q.is_file():
                return q
        return None

    normal_paths: list[Path] = []
    dfc: list[tuple[Path, Path]] = []
    missing_files = 0
    for fname in normal:
        p = _resolve(fname)
        if p is None:
            log_error(f"  [warn] image not found for the PDF: {fname}")
            missing_files += 1
        else:
            normal_paths.append(p)
    for front, back in dfc_pairs:
        pf, pb = _resolve(front), _resolve(back)
        if pf is None or pb is None:
            log_error(f"  [warn] DFC images not found for the PDF: {front}, {back}")
            missing_files += 1
        else:
            dfc.append((pf, pb))
    if missing_files:
        log_error(f"  [warn] {missing_files} image(s) missing for the PDF")

    front_paths = [f for f, _b in dfc]
    back_paths = [b for _f, b in dfc]

    # normal sheets (9 per page, deck order)
    normal_pages: list[tuple[list[Path], bool]] = [
        (normal_paths[i:i + CARDS_PER_PAGE], False)
        for i in range(0, len(normal_paths), CARDS_PER_PAGE)
    ]
    # DFC sheets: all fronts, then all backs; back chunk k mirrors the grid of
    # front chunk k (same slots, left-right reversed) so the sheets are
    # complementary for gluing.  Back images stay straight (not mirrored).
    # `duplex` alternates front sheet k / back sheet k instead (long-edge flip).
    front_pages = [(front_paths[i:i + CARDS_PER_PAGE], False)
                   for i in range(0, len(front_paths), CARDS_PER_PAGE)]
    back_pages = [(back_paths[i:i + CARDS_PER_PAGE], True)   # mirror positions
                  for i in range(0, len(back_paths), CARDS_PER_PAGE)]
    if duplex:
        dfc_pages = [p for pair in zip(front_pages, back_pages) for p in pair]
    else:
        dfc_pages = front_pages + back_pages

    n_normal = n_dfc = 0
    if normal_pages:
        normal_price = len(normal_paths) * price
        price_text = f"{len(normal_paths)} cards x {price:.2f} EUR" \
                     f" = {normal_price:.2f} EUR"
        n_normal = _write_pdf(normal_pages, out_pdf, dpi, page_w_mm, page_h_mm,
                              gap_mm, bleed_mm, cut_marks, deck_name,
                              price_text if price_label else None)
        print(f"made  {out_pdf}  ({n_normal} page(s), {dpi} dpi, 9 cards/page, "
              f"{len(normal_paths)} normal instance(s), {normal_price:.2f} EUR)")
    elif normal_paths:
        log_error("  [warn] no normal card images to put in the PDF")

    if dfc_pages:
        dfc_pdf = out_pdf.with_name(out_pdf.stem + "-dfc" + out_pdf.suffix)
        bp = price if back_price is None else back_price
        dfc_price = len(dfc) * (price + bp)
        if bp == price:
            price_text = f"{len(dfc)} double-faced (x2) x {price:.2f} EUR" \
                         f" = {dfc_price:.2f} EUR"
        else:
            price_text = f"{len(dfc)} fronts x {price:.2f} + {len(dfc)} backs" \
                         f" x {bp:.2f} EUR = {dfc_price:.2f} EUR"
        n_dfc = _write_pdf(dfc_pages, dfc_pdf, dpi, page_w_mm, page_h_mm,
                           gap_mm, bleed_mm, cut_marks, deck_name,
                           price_text if price_label else None)
        print(f"made  {dfc_pdf}  ({n_dfc} page(s), {dpi} dpi, 9 cards/page, "
              f"{len(dfc)} double-faced instance(s), {dfc_price:.2f} EUR, "
              f"backs with mirrored grid)")
    elif dfc:
        log_error("  [warn] no double-faced card images to put in the PDF")

    if n_normal == 0 and n_dfc == 0:
        log_error("  [warn] no card images to put in the PDF")
    return n_normal, n_dfc


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Download card images for an mtgprint deck list from Scryfall "
                    "and upscale them with Upscayl.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    ap.add_argument("deck", type=Path, help="mtgprint-format deck list (.txt)")
    ap.add_argument("--out", type=Path, default=None,
                    help="output root (default: '<deck stem>_images' next to the deck)")
    ap.add_argument("--no-upscale", action="store_true",
                    help="only download images, skip Upscayl")
    ap.add_argument("--scale", type=int, default=DEFAULT_SCALE, choices=(2, 3, 4),
                    help="Upscayl upscale factor")
    ap.add_argument("--model", default=DEFAULT_MODEL,
                    help="Upscayl model name (must exist in the models dir)")
    ap.add_argument("--upscayl", type=Path, default=None,
                    help="path to upscayl-bin.exe (default: auto-detect)")
    ap.add_argument("--models", type=Path, default=None,
                    help="Upscayl models directory (default: next to the binary)")
    ap.add_argument("--faces", choices=("all", "front"), default="all",
                    help="which faces of multi-faced cards to download")
    ap.add_argument("--workers", type=int, default=MAX_WORKERS,
                    help="parallel image downloads")
    ap.add_argument("--force", action="store_true",
                    help="re-download and re-upscale everything")
    ap.add_argument("--no-pdf", action="store_true",
                    help="do not write the combined cards PDF (stampe.pdf is "
                         "generated automatically otherwise)")
    ap.add_argument("--dpi", type=int, default=DEFAULT_DPI,
                    help="resolution of the PDF sheets (default: 1200; use "
                         "--dpi 600 if the PDF gets too large)")
    ap.add_argument("--bleed", type=float, default=BLEED_MM,
                    help=f"generated bleed ring around every card in mm: the "
                         f"card's own edge colours are mirrored outward by this "
                         f"much, so cutting errors never show paper white "
                         f"(default: {BLEED_MM:g}; 0 disables it)")
    ap.add_argument("--printer-margin", type=float, default=PRINTER_MARGIN_DEFAULT,
                    help=f"automatic margin the printer adds on each of the 4 "
                         f"sheet borders in mm: the PDF page becomes the "
                         f"printable area (A4 minus this margin x2) so the cards "
                         f"always print at exactly {CARD_W_MM:g} x {CARD_H_MM:g} mm "
                         f"(default: {PRINTER_MARGIN_DEFAULT:g}; use 0 for a "
                         f"borderless printer)")
    ap.add_argument("--gap", type=float, default=None,
                    help=f"space between cards in mm (default: auto, shrinks to "
                         f"fit the printable area while keeping the corner "
                         f"cut-marks)")
    ap.add_argument("--no-cut-lines", action="store_true",
                    help="do not draw the dashed corner cut-marks on the sheets")
    ap.add_argument("--price", type=float, default=PRICE_PER_PRINT,
                    help=f"price per card print in EUR (default: {PRICE_PER_PRINT:g}; "
                         f"double-faced cards count as 2 prints)")
    ap.add_argument("--holo", action="store_true",
                    help=f"holographic paper: price per print x{HOLO_PRICE_FACTOR} "
                         f"(double-faced cards: fronts only, see --holo-backs)")
    ap.add_argument("--holo-backs", action="store_true",
                    help="with --holo, the double-faced backs are holographic too")
    ap.add_argument("--no-price-label", action="store_true",
                    help="do not print the price at the bottom of the PDF pages "
                         "(it is still computed and shown on the console)")
    ap.add_argument("--duplex", action="store_true",
                    help="stampe-dfc.pdf alternates fronts/backs sheets (duplex, "
                         "long-edge flip) instead of all fronts then all backs")
    ap.add_argument("--dry-run", action="store_true",
                    help="resolve cards and print the plan, download nothing")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):  # Windows console: avoid Unicode errors
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args(argv)
    if not args.deck.is_file():
        print(f"error: deck list not found: {args.deck}")
        return 2

    out_root = args.out or Path(f"{args.deck.stem}_images")
    # Card/download errors are appended to <out>/errors.log (dry run: console only).
    init_error_log(None if args.dry_run else out_root / ERROR_LOG_NAME)

    entries = read_deck_list(args.deck)
    if not entries:
        log_error(f"error: no card lines parsed from {args.deck}")
        return 2
    print(f"Parsed {len(entries)} deck entries from {args.deck}")

    # 1) Resolve every unique card (one image per card, whatever its
    #    quantity).  Local-image lines need no resolution: the file is already
    #    on this machine (validated while the deck list was parsed).
    cards: dict[tuple[str, str], tuple[int, DeckEntry, dict]] = {}
    local_sources: dict[tuple[str, str], tuple[int, DeckEntry]] = {}
    for idx, entry in enumerate(entries):
        key = (entry.set_code, entry.number)
        if entry.is_local:
            if key not in local_sources:        # "local" + absolute path
                local_sources[key] = (idx, entry)
            continue
        if key in cards:
            continue
        card = resolve_card(entry)
        if card is None:
            log_error(f"  [warn] unresolved: {entry.qty}x {entry.name} ({entry.set_code}) {entry.number}")
            continue
        cards[key] = (idx, entry, card)
        qty = f" x{entry.qty}" if entry.qty > 1 else ""
        print(f"  ok    {idx:>3} {card['name']} [{card.get('set')} #{card.get('collector_number')}]"
              f"{qty} layout={card.get('layout')}")
    if not cards and not local_sources:
        log_error("error: no cards could be resolved")
        return 1
    msg = f"Resolved {len(cards)} unique card(s)"
    if local_sources:
        msg += f" and {len(local_sources)} local image(s)"
    print(msg)

    # 2) Build the download plan (index = deck position, keeps print order).
    width = max(3, len(str(len(entries))))   # indices are deck positions
    jobs: list[tuple[str, str, Path]] = []
    card_files: dict[tuple[str, str], list[str]] = {}
    images_dir = out_root / "images"
    for (set_code, number), (idx, entry, card) in cards.items():
        card_jobs = card_image_jobs(card, idx, width, args.faces)
        if not card_jobs:
            log_error(f"  [warn] no image available for {card['name']}")
        card_files[(set_code, number)] = [fname for fname, _url in card_jobs]
        for fname, url in card_jobs:
            jobs.append((fname, url, images_dir))
            print(f"  plan  {fname}")

    if not jobs and not local_sources:
        log_error("error: no card images to download")
        return 1

    if args.dry_run:
        print(f"dry run: {len(jobs)} image(s) would be downloaded to {images_dir}")
        for _key, (_idx, entry) in local_sources.items():
            for face in (entry.local, entry.local_back):
                if face is None:
                    continue
                size = image_size(face)
                how = ("used as-is" if size and local_is_final(size, args.dpi)
                       else f"upscaled x{args.scale}")
                dim = f"{size[0]}x{size[1]}" if size else "size unknown"
                print(f"  plan  local {face} ({dim}, {how})"
                      + (f" x{entry.qty}" if entry.qty > 1 else ""))
        return 0

    # 3) Stage the local images into images/ (copied from disk, no download).
    #    Art already at print resolution is used as-is; smaller files are
    #    queued for the Upscayl batch in step 5.
    images_dir.mkdir(parents=True, exist_ok=True)
    failures = 0
    finals: set[str] = set()             # staged names that must skip Upscayl
    for (key, (idx, entry)) in local_sources.items():
        faces = [False, True] if entry.local_back is not None else [False]
        names: list[str] = []
        for back in faces:                 # front, then the back of a local DFC
            staged = stage_local(entry, idx, width, args.dpi, args.scale,
                                 images_dir, args.force, back)
            if staged is None:
                break
            fname, kind, note = staged
            names.append(fname)
            if kind == "final":
                finals.add(fname)
            print(note)
        if len(names) != len(faces):
            failures += 1
            continue
        card_files[key] = names            # 2 names = double-faced (front, back)

    # 4) Download the Scryfall images.
    if jobs:
        workers = min(max(1, args.workers), 16)
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(lambda j: download_one(j, args.force), jobs))
        ok = sum(1 for r in results if r)
        failures += len(jobs) - ok
        print(f"Downloaded/skipped {ok}/{len(jobs)} image(s) -> {images_dir}")
        if ok == 0:
            log_error("summary: no image could be downloaded")
            return 1
    else:
        print("No Scryfall images to download (local-image deck only)")

    # 5) Upscale with Upscayl (unless --no-upscale).
    missing = 0
    upscaled_dir = out_root / "upscaled"
    if args.no_upscale:
        print("Skipping Upscayl (--no-upscale)")
    else:
        bin_path = Path(args.upscayl) if args.upscayl else find_upscayl()
        if bin_path is None or not bin_path.is_file():
            log_error("error: upscayl-bin.exe not found (images are in %s)" % images_dir)
            log_error("       pass --upscayl PATH, or set the UPSCAYL_BIN environment variable")
            failures += 1
        else:
            models_dir = args.models or find_models_dir(bin_path)
            if models_dir is None:
                log_error("error: Upscayl models directory not found (pass --models DIR)")
                failures += 1
            else:
                model_files = [models_dir / f"{args.model}{ext}" for ext in (".param", ".bin")]
                if not all(p.is_file() for p in model_files):
                    available = ", ".join(sorted(p.stem for p in models_dir.glob("*.param")))
                    log_error(f"error: model {args.model!r} not found in {models_dir}")
                    log_error(f"       available models: {available}")
                    failures += 1
                else:
                    missing = upscale(images_dir, upscaled_dir, bin_path,
                                      models_dir, args.model, args.scale,
                                      args.force, finals)
                    failures += missing

    # 6) Print manifest: every instance of every card (deck line x quantity).
    #    A normal card is 1 print; a double-faced card is 2 prints (front+back).
    normal_items: list[str] = []
    dfc_pairs: list[tuple[str, str]] = []
    for entry in entries:
        files = card_files.get((entry.set_code, entry.number))
        if not files:
            continue                       # unresolved / no image
        for _ in range(entry.qty):         # every instance, incl. qty > 1
            if len(files) == 1:
                normal_items.append(files[0])
            else:                          # double-faced: front + back
                if len(files) > 2:
                    log_error(f"  [warn] {entry.name} has {len(files)} faces; "
                              f"only the first two are printed")
                dfc_pairs.append((files[0], files[1]))
    prints = len(normal_items) + 2 * len(dfc_pairs)
    back_price = args.price                # DFC backs: plain paper unless --holo-backs
    if args.holo:
        args.price *= HOLO_PRICE_FACTOR
        if args.holo_backs:
            back_price = args.price
        print(f"Holographic paper: {args.price:.2f} EUR per print"
              + ("" if args.holo_backs or not dfc_pairs
                 else f" (double-faced backs on plain paper: {back_price:.2f} EUR)"))
    total = (len(normal_items) + len(dfc_pairs)) * args.price \
        + len(dfc_pairs) * back_price
    print(f"Price: {prints} print(s) ({len(normal_items)} normal + "
          f"{len(dfc_pairs)} double-faced x2) = {total:.2f} EUR")

    # 7) Cards PDF: 9 cards per A4 sheet, dashed sharp corner cut-marks outside
    #    the cut, 1200 dpi by default.  Built from the upscaled images when
    #    available, otherwise from the originals (local images staged in
    #    images/ resolve through the fallback dir).  Normal cards -> stampe.pdf,
    #    double-faced cards -> stampe-dfc.pdf (complementary front/back sheets).
    pdf_pages = 0
    if not args.no_pdf:
        if not HAS_PIL:
            log_error("error: Pillow is required for the PDF — run: pip install pillow")
            failures += 1
        else:
            src = upscaled_dir if (not args.no_upscale and upscaled_dir.is_dir()
                                   and any(upscaled_dir.glob("*.png"))) else images_dir
            pdf_pages, dfc_pages = build_cards_pdf(src, out_root / "stampe.pdf",
                                                   args.dpi, args.printer_margin,
                                                   args.bleed,
                                                   not args.no_cut_lines,
                                                   normal_items, dfc_pairs,
                                                   args.price, args.deck.name,
                                                   args.gap, images_dir,
                                                   back_price, args.duplex,
                                                   not args.no_price_label)
            if pdf_pages == 0 and dfc_pages == 0:
                failures += 1

    if failures:
        log_error(f"summary: {failures} download/upscale/PDF problem(s) "
                  f"— see {ERROR_LOG_NAME}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
