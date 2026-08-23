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

Output layout (``--out DIR``, default ``<deck>_images`` next to the deck)::

    DIR/images/000_Adrix and Nev, Twincasters.png    original 744x1040 PNG
    DIR/upscaled/000_Adrix and Nev, Twincasters.png  Upscayl output (4x)

Only the Python standard library is required — no pip installs.

Re-run safe: images already downloaded are skipped and only the still-missing
upscaled images are sent to Upscayl (``--force`` redoes everything).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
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

# <qty> <name> (<set>) <number> — set code may contain digits (2x2),
# collector numbers may be non-numeric (plst: EXO-38) or star-suffixed (276★).
LINE_RE = re.compile(
    r"^\s*(\d+)\s+(.*?)\s+\(([A-Za-z0-9]+)\)\s+([A-Za-z0-9\-★]+)\s*$"
)
INVALID_FS_CHARS = re.compile(r'[<>:"\\|?*]')
MULTI_SPACE = re.compile(r"\s+")

# ---------------------------------------------------------------------------
# Deck list parsing
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DeckEntry:
    qty: int
    name: str
    set_code: str
    number: str


def read_deck_list(path: Path) -> list[DeckEntry]:
    """Parse an mtgprint deck list, tolerating UTF-8 / UTF-16 / latin-1."""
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
        if not m:
            print(f"  [warn] line {lineno}: cannot parse: {line!r}")
            continue
        qty, name, set_code, number = m.groups()
        entries.append(DeckEntry(int(qty), name.strip(), set_code, number))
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
    print(f"  [error] request failed after {MAX_RETRIES} tries: {url}")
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
            print(f"  [warn] no image for {card['name']} ({label} face)")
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
                print(f"  fail  {fname}: {e}")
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
            model: str, scale: int, force: bool) -> int:
    """Batch-upscale the images with upscayl-bin, incrementally.

    Returns the number of images Upscayl failed to produce (0 = all good).
    """
    upscaled_dir.mkdir(parents=True, exist_ok=True)
    todo = [p for p in sorted(images_dir.glob("*.png"))
            if force or not (upscaled_dir / p.name).is_file()]
    if not todo:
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
        print(f"upscayl failed (exit {proc.returncode}) — see {log_path}")
        shutil.rmtree(pending, ignore_errors=True)
        sys.exit(1)

    moved = missing = 0
    for img in todo:
        src = out_dir / img.name
        if src.is_file():
            shutil.move(str(src), upscaled_dir / img.name)
            moved += 1
        else:
            missing += 1
            print(f"  [warn] no upscaled output for {img.name}")
    shutil.rmtree(pending, ignore_errors=True)
    tail = f" ({missing} missing)" if missing else ""
    print(f"Upscaled {moved} image(s) -> {upscaled_dir}{tail}")
    return missing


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

    entries = read_deck_list(args.deck)
    if not entries:
        print(f"error: no card lines parsed from {args.deck}")
        return 2
    print(f"Parsed {len(entries)} deck entries from {args.deck}")

    # 1) Resolve every unique card (one image per card, whatever its quantity).
    cards: dict[tuple[str, str], tuple[int, DeckEntry, dict]] = {}
    for idx, entry in enumerate(entries):
        key = (entry.set_code, entry.number)
        if key in cards:
            continue
        card = resolve_card(entry)
        if card is None:
            print(f"  [warn] unresolved: {entry.qty}x {entry.name} ({entry.set_code}) {entry.number}")
            continue
        cards[key] = (idx, entry, card)
        qty = f" x{entry.qty}" if entry.qty > 1 else ""
        print(f"  ok    {idx:>3} {card['name']} [{card.get('set')} #{card.get('collector_number')}]"
              f"{qty} layout={card.get('layout')}")
    if not cards:
        print("error: no cards could be resolved")
        return 1
    print(f"Resolved {len(cards)} unique card(s)")

    # 2) Build the download plan (index = deck position, keeps print order).
    width = max(3, len(str(len(entries))))   # indices are deck positions
    jobs: list[tuple[str, str, Path]] = []
    images_dir = (args.out or Path(f"{args.deck.stem}_images")) / "images"
    for (set_code, number), (idx, entry, card) in cards.items():
        card_jobs = card_image_jobs(card, idx, width, args.faces)
        if not card_jobs:
            print(f"  [warn] no image available for {card['name']}")
        for fname, url in card_jobs:
            jobs.append((fname, url, images_dir))
            print(f"  plan  {fname}")
    if not jobs:
        print("error: no card images to download")
        return 1

    if args.dry_run:
        print(f"dry run: {len(jobs)} image(s) would be downloaded to {images_dir}")
        return 0

    # 3) Download.
    workers = min(max(1, args.workers), 16)
    images_dir.mkdir(parents=True, exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda j: download_one(j, args.force), jobs))
    ok = sum(1 for r in results if r)
    print(f"Downloaded/skipped {ok}/{len(jobs)} image(s) -> {images_dir}")

    if args.no_upscale:
        print("Skipping Upscayl (--no-upscale)")
        return 0 if ok == len(jobs) else 1
    if ok == 0:
        return 1

    # 4) Upscale with Upscayl.
    bin_path = Path(args.upscayl) if args.upscayl else find_upscayl()
    if bin_path is None or not bin_path.is_file():
        print("error: upscayl-bin.exe not found (images are in %s)" % images_dir)
        print("       pass --upscayl PATH, or set the UPSCAYL_BIN environment variable")
        return 1
    models_dir = args.models or find_models_dir(bin_path)
    if models_dir is None:
        print("error: Upscayl models directory not found (pass --models DIR)")
        return 1
    model_files = [models_dir / f"{args.model}{ext}" for ext in (".param", ".bin")]
    if not all(p.is_file() for p in model_files):
        available = ", ".join(sorted(p.stem for p in models_dir.glob("*.param")))
        print(f"error: model {args.model!r} not found in {models_dir}")
        print(f"       available models: {available}")
        return 1

    upscaled_dir = (args.out or Path(f"{args.deck.stem}_images")) / "upscaled"
    missing = upscale(images_dir, upscaled_dir, bin_path, models_dir,
                      args.model, args.scale, args.force)
    if missing or ok < len(jobs):   # be honest: partial success is not exit 0
        print(f"warning: {len(jobs) - ok} download(s) and/or {missing} upscale(s) failed")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
