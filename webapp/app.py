"""Printing Press web: genera i PDF di stampa delle carte MTG custom.

Fa da interfaccia web a ``mtg_custom_card.py`` (che a sua volta usa la
pipeline ufficiale ``mtg_deck_images.py``): si carica il fronte (e, se si
vuole, un retro), si scelgono copie e impaginazione e si scarica il PDF
"prima tutti i fronti, poi tutti i retri" (o alternato per il fronte/retro).
Nessun prezzo: il PDF è generato con ``--no-price-label``.

Accesso solo su invito: al primo avvio viene creato l'amministratore
(ADMIN_EMAIL / ADMIN_PASSWORD), che crea i link di invito dalla pagina Utenti.

Variabili d'ambiente:
  DATA_DIR        cartella persistente (database e lavori), default /data
  SECRET_KEY      chiave dei cookie di sessione (vuota: generata e salvata in
                  DATA_DIR/secret_key al primo avvio)
  ADMIN_EMAIL     email dell'amministratore creato al primo avvio
  ADMIN_PASSWORD  sua password iniziale (cambio obbligatorio al primo accesso)
  RETENTION_DAYS  giorni dopo cui i lavori vengono cancellati (default 7)
  PUBLIC_URL      indirizzo pubblico, per i link di invito (facoltativo)
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import io
import json
import os
import queue
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               RedirectResponse, Response)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image
from starlette.middleware.sessions import SessionMiddleware

HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = Path(os.environ.get("SCRIPTS_DIR", HERE.parent))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
JOBS_DIR = DATA_DIR / "jobs"
DB_PATH = DATA_DIR / "printing-press.db"
DEFAULT_BACK = HERE / "assets" / "card-back-standard.png"
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "7"))
INVITE_DAYS = 7
MAX_UPLOAD = 30 * 1024 * 1024
MAX_COPIES = 900
JOB_TIMEOUT = 60 * 60

app = FastAPI(title="Printing Press", docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=str(HERE / "templates"))
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

def _load_secret() -> str:
    """SECRET_KEY dall'ambiente, altrimenti una chiave casuale salvata (0600)
    nel volume dati, così le sessioni sopravvivono ai riavvii."""
    env = os.environ.get("SECRET_KEY")
    if env:
        return env
    path = DATA_DIR / "secret_key"
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if path.is_file():
            return path.read_text().strip()
        key = secrets.token_urlsafe(48)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(key)
        return key
    except OSError as e:
        print(f"[warn] cannot persist the session key ({e}): sessions reset at "
              f"every restart", flush=True)
        return secrets.token_urlsafe(48)


_secret = _load_secret()
app.add_middleware(SessionMiddleware, secret_key=_secret, session_cookie="pp_session",
                   max_age=14 * 24 * 3600, same_site="lax",
                   https_only=os.environ.get("COOKIE_SECURE", "1") == "1")


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    pw_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    must_change INTEGER NOT NULL DEFAULT 0,
    session_gen INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_login TEXT
);
CREATE TABLE IF NOT EXISTS invites (
    id INTEGER PRIMARY KEY,
    token_hash TEXT UNIQUE NOT NULL,
    email TEXT,
    note TEXT NOT NULL DEFAULT '',
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    used_at TEXT,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    params TEXT NOT NULL,
    log TEXT NOT NULL DEFAULT '',
    pdf_name TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
"""


def hash_pw(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${h.hex()}"


def check_pw(password: str, stored: str) -> bool:
    try:
        _algo, n, r, p, salt, h = stored.split("$")
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n),
                             r=int(r), p=int(p), dklen=len(bytes.fromhex(h)))
        return hmac.compare_digest(got.hex(), h)
    except Exception:
        return False


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.executescript(SCHEMA)
        if con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            email = os.environ.get("ADMIN_EMAIL", "admin@example.com").strip().lower()
            password = os.environ.get("ADMIN_PASSWORD")
            if not password:
                password = secrets.token_urlsafe(12)
                print(f"[init] ADMIN_PASSWORD not set; generated one for {email}: "
                      f"{password}", flush=True)
            con.execute("INSERT INTO users(email, name, pw_hash, is_admin, must_change, "
                        "created_at) VALUES (?,?,?,1,1,?)",
                        (email, "Amministratore", hash_pw(password), now()))
            print(f"[init] default admin created: {email}", flush=True)
        # lavori interrotti da un riavvio
        con.execute("UPDATE jobs SET status='failed', log=log || ?, finished_at=? "
                    "WHERE status IN ('queued','running')",
                    ("\n[interrotto: il servizio è stato riavviato, rilancia il lavoro]\n",
                     now()))


# ---------------------------------------------------------------------------
# Session helpers
# ---------------------------------------------------------------------------
def current_user(request: Request) -> sqlite3.Row | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    with db() as con:
        u = con.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    if u is None or u["session_gen"] != request.session.get("gen"):
        request.session.clear()
        return None
    return u


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(24)
        request.session["csrf"] = tok
    return tok


def csrf_ok(request: Request, token: str) -> bool:
    return bool(token) and hmac.compare_digest(token, request.session.get("csrf", ""))


def render(request: Request, name: str, user=None, status_code: int = 200, **ctx):
    flash = request.session.pop("flash", None)
    return templates.TemplateResponse(
        request, name,
        {"user": user, "csrf": csrf_token(request), "flash": flash, **ctx},
        status_code=status_code)


def flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session["flash"] = {"msg": msg, "kind": kind}


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


class Guard(Exception):
    def __init__(self, response):
        self.response = response


@app.exception_handler(Guard)
async def _guard(_request: Request, exc: Guard):
    return exc.response


def require_user(request: Request, admin: bool = False,
                 allow_must_change: bool = False) -> sqlite3.Row:
    u = current_user(request)
    if u is None:
        raise Guard(redirect("/login"))
    if u["must_change"] and not allow_must_change:
        raise Guard(redirect("/account?first=1"))
    if admin and not u["is_admin"]:
        raise Guard(Response("Accesso riservato agli amministratori", status_code=403))
    return u


def require_csrf(request: Request, token: str) -> None:
    if not csrf_ok(request, token):
        raise Guard(Response("Richiesta non valida (CSRF): ricarica la pagina",
                             status_code=400))


# Login rate limit (per IP + email), in memoria
_fails: dict[str, list[float]] = {}
_fails_lock = threading.Lock()


def too_many(key: str) -> bool:
    cutoff = time.time() - 900
    with _fails_lock:
        lst = [t for t in _fails.get(key, []) if t > cutoff]
        _fails[key] = lst
        return len(lst) >= 8


def note_fail(key: str) -> None:
    with _fails_lock:
        _fails.setdefault(key, []).append(time.time())


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")


PW_RULE = "almeno 10 caratteri"


def pw_valid(pw: str) -> bool:
    return len(pw) >= 10


# ---------------------------------------------------------------------------
# Auth pages
# ---------------------------------------------------------------------------
@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if current_user(request):
        return redirect("/")
    return render(request, "login.html")


@app.post("/login")
def login(request: Request, email: str = Form(""), password: str = Form(""),
          csrf: str = Form("")):
    require_csrf(request, csrf)
    email = email.strip().lower()
    key = f"{client_ip(request)}|{email}"
    if too_many(key):
        return render(request, "login.html", email=email, status_code=429,
                      error="Troppi tentativi: riprova tra qualche minuto.")
    with db() as con:
        u = con.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if u is None or not u["active"] or not check_pw(password, u["pw_hash"]):
        note_fail(key)
        return render(request, "login.html", email=email, status_code=401,
                      error="Email o password non corretti.")
    request.session.clear()
    request.session.update({"uid": u["id"], "gen": u["session_gen"]})
    with db() as con:
        con.execute("UPDATE users SET last_login=? WHERE id=?", (now(), u["id"]))
    return redirect("/account?first=1" if u["must_change"] else "/")


@app.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    require_csrf(request, csrf)
    request.session.clear()
    return redirect("/login")


@app.get("/account", response_class=HTMLResponse)
def account(request: Request, first: int = 0):
    u = require_user(request, allow_must_change=True)
    return render(request, "account.html", user=u, first=bool(u["must_change"]))


@app.post("/account")
def account_save(request: Request, current: str = Form(""), new: str = Form(""),
                 confirm: str = Form(""), name: str = Form(""), csrf: str = Form("")):
    u = require_user(request, allow_must_change=True)
    require_csrf(request, csrf)
    err = None
    if not check_pw(current, u["pw_hash"]):
        err = "La password attuale non è corretta."
    elif new != confirm:
        err = "Le due password nuove non coincidono."
    elif not pw_valid(new):
        err = f"La password nuova deve avere {PW_RULE}."
    elif new == current:
        err = "La password nuova deve essere diversa da quella attuale."
    if err:
        return render(request, "account.html", user=u, first=bool(u["must_change"]),
                      error=err, status_code=400)
    with db() as con:
        con.execute("UPDATE users SET pw_hash=?, must_change=0, name=?, "
                    "session_gen=session_gen+1 WHERE id=?",
                    (hash_pw(new), name.strip()[:80] or u["name"], u["id"]))
        gen = con.execute("SELECT session_gen FROM users WHERE id=?",
                          (u["id"],)).fetchone()[0]
    request.session["gen"] = gen
    flash(request, "Password aggiornata.")
    return redirect("/")


def find_invite(token: str) -> sqlite3.Row | None:
    with db() as con:
        inv = con.execute("SELECT * FROM invites WHERE token_hash=?",
                          (token_hash(token),)).fetchone()
    if (inv is None or inv["revoked"] or inv["used_at"]
            or inv["expires_at"] < now()):
        return None
    return inv


@app.get("/invite/{token}", response_class=HTMLResponse)
def invite_form(request: Request, token: str):
    inv = find_invite(token)
    if inv is None:
        return render(request, "invite.html", invalid=True, status_code=404)
    return render(request, "invite.html", inv=inv, token=token)


@app.post("/invite/{token}")
def invite_accept(request: Request, token: str, email: str = Form(""),
                  name: str = Form(""), password: str = Form(""),
                  confirm: str = Form(""), csrf: str = Form("")):
    require_csrf(request, csrf)
    inv = find_invite(token)
    if inv is None:
        return render(request, "invite.html", invalid=True, status_code=404)
    email = (inv["email"] or email).strip().lower()
    err = None
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        err = "Inserisci un indirizzo email valido."
    elif password != confirm:
        err = "Le due password non coincidono."
    elif not pw_valid(password):
        err = f"La password deve avere {PW_RULE}."
    if not err:
        with db() as con:
            if con.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                err = "Esiste già un account con questa email."
    if err:
        return render(request, "invite.html", inv=inv, token=token, error=err,
                      email=email, name=name, status_code=400)
    with db() as con:
        cur = con.execute(
            "UPDATE invites SET used_at=? WHERE id=? AND used_at IS NULL AND revoked=0",
            (now(), inv["id"]))
        if cur.rowcount != 1:
            return render(request, "invite.html", invalid=True, status_code=404)
        uid = con.execute("INSERT INTO users(email, name, pw_hash, is_admin, created_at) "
                          "VALUES (?,?,?,?,?)",
                          (email, name.strip()[:80], hash_pw(password), inv["is_admin"],
                           now())).lastrowid
        con.execute("UPDATE invites SET used_by=? WHERE id=?", (uid, inv["id"]))
    request.session.clear()
    request.session.update({"uid": uid, "gen": 0})
    flash(request, "Benvenuto! Il tuo account è pronto.")
    return redirect("/")


# ---------------------------------------------------------------------------
# Admin: users and invites
# ---------------------------------------------------------------------------
def base_url(request: Request) -> str:
    pub = os.environ.get("PUBLIC_URL", "").rstrip("/")
    if pub:
        return pub
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", ""))
    return f"{proto}://{host}"


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request):
    u = require_user(request, admin=True)
    with db() as con:
        users = con.execute("SELECT u.*, (SELECT COUNT(*) FROM jobs j WHERE j.user_id=u.id) "
                            "AS jobs FROM users u ORDER BY u.created_at").fetchall()
        invites = con.execute(
            "SELECT i.*, u.email AS used_email FROM invites i LEFT JOIN users u "
            "ON u.id=i.used_by ORDER BY i.created_at DESC LIMIT 50").fetchall()
    new_link = request.session.pop("new_invite", None)
    return render(request, "admin.html", user=u, users=users, invites=invites,
                  new_link=new_link, now=now())


@app.post("/admin/invites")
def admin_invite(request: Request, email: str = Form(""), note: str = Form(""),
                 is_admin: str = Form(""), csrf: str = Form("")):
    u = require_user(request, admin=True)
    require_csrf(request, csrf)
    token = secrets.token_urlsafe(32)
    expires = (dt.datetime.now(dt.timezone.utc)
               + dt.timedelta(days=INVITE_DAYS)).isoformat(timespec="seconds")
    email = email.strip().lower() or None
    with db() as con:
        con.execute("INSERT INTO invites(token_hash, email, note, is_admin, created_by, "
                    "created_at, expires_at) VALUES (?,?,?,?,?,?,?)",
                    (token_hash(token), email, note.strip()[:120],
                     1 if is_admin else 0, u["id"], now(), expires))
    request.session["new_invite"] = f"{base_url(request)}/invite/{token}"
    return redirect("/admin")


@app.post("/admin/invites/{iid}/revoke")
def admin_invite_revoke(request: Request, iid: int, csrf: str = Form("")):
    require_user(request, admin=True)
    require_csrf(request, csrf)
    with db() as con:
        con.execute("UPDATE invites SET revoked=1 WHERE id=? AND used_at IS NULL", (iid,))
    flash(request, "Invito revocato.")
    return redirect("/admin")


@app.post("/admin/users/{uid}")
def admin_user(request: Request, uid: int, action: str = Form(""), csrf: str = Form("")):
    me = require_user(request, admin=True)
    require_csrf(request, csrf)
    if uid == me["id"] and action in ("disable", "delete", "demote"):
        flash(request, "Non puoi farlo sul tuo stesso account.", "error")
        return redirect("/admin")
    with db() as con:
        target = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if target is None:
            return redirect("/admin")
        if action == "disable":
            con.execute("UPDATE users SET active=0, session_gen=session_gen+1 WHERE id=?",
                        (uid,))
            msg = f"{target['email']} disattivato."
        elif action == "enable":
            con.execute("UPDATE users SET active=1 WHERE id=?", (uid,))
            msg = f"{target['email']} riattivato."
        elif action == "promote":
            con.execute("UPDATE users SET is_admin=1 WHERE id=?", (uid,))
            msg = f"{target['email']} ora è amministratore."
        elif action == "demote":
            con.execute("UPDATE users SET is_admin=0 WHERE id=?", (uid,))
            msg = f"{target['email']} non è più amministratore."
        elif action == "reset":
            temp = secrets.token_urlsafe(9)
            con.execute("UPDATE users SET pw_hash=?, must_change=1, "
                        "session_gen=session_gen+1 WHERE id=?", (hash_pw(temp), uid))
            msg = (f"Password temporanea per {target['email']}: {temp} "
                   f"(da cambiare al primo accesso; non verrà mostrata di nuovo)")
        elif action == "delete":
            jobs = [r[0] for r in con.execute("SELECT id FROM jobs WHERE user_id=?", (uid,))]
            con.execute("DELETE FROM users WHERE id=?", (uid,))
            for jid in jobs:
                shutil.rmtree(JOBS_DIR / jid, ignore_errors=True)
            msg = f"{target['email']} eliminato con i suoi lavori."
        else:
            msg = "Azione sconosciuta."
    flash(request, msg)
    return redirect("/admin")


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------
_queue: "queue.Queue[str]" = queue.Queue()

# righe del log dello script che parlano di prezzi: mai mostrate
PRICE_RE = re.compile(r"EUR|price|prezz|holographic", re.I)


def run_job(jid: str) -> None:
    jdir = JOBS_DIR / jid
    with db() as con:
        row = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        if row is None:
            return
        con.execute("UPDATE jobs SET status='running', started_at=? WHERE id=?",
                    (now(), jid))
    p = json.loads(row["params"])
    cmd = [sys.executable, "-u", str(SCRIPTS_DIR / "mtg_custom_card.py"),
           str(jdir / f"{p['stem']}.png"), "--back", str(jdir / p["back_file"]),
           "--copies", str(p["copies"]),
           "--front-text", p["front_text"], "--back-text", p["back_text"],
           "--no-upscale", "--no-price-label",
           "--out", str(jdir / "out"),
           "--dpi", str(p["dpi"]), "--bleed", str(p["bleed"]),
           "--printer-margin", str(p["printer_margin"])]
    if p["keep_front_border"]:
        cmd.append("--keep-front-border")
    if not p["fill"]:
        cmd.append("--no-fill")
    if p["duplex"]:
        cmd.append("--duplex")
    if not p["cut_lines"]:
        cmd.append("--no-cut-lines")
    lines: list[str] = []
    status = "failed"
    try:
        proc = subprocess.Popen(cmd, cwd=jdir, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        deadline = time.time() + JOB_TIMEOUT
        last_flush = 0.0
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\n").replace(str(jdir) + "/", "")
            if not PRICE_RE.search(line):
                lines.append(line)
            if time.time() - last_flush > 1:
                last_flush = time.time()
                with db() as con:
                    con.execute("UPDATE jobs SET log=? WHERE id=?",
                                ("\n".join(lines[-400:]), jid))
            if time.time() > deadline:
                proc.kill()
                lines.append("[tempo massimo superato]")
                break
        rc = proc.wait()
        pdf = jdir / "out" / "stampe-dfc.pdf"
        if rc == 0 and pdf.is_file():
            status = "done"
        else:
            lines.append(f"[errore: lo script è uscito con codice {rc}]")
    except Exception as e:  # pragma: no cover
        lines.append(f"[errore interno: {e}]")
    with db() as con:
        con.execute("UPDATE jobs SET status=?, log=?, finished_at=?, pdf_name=? WHERE id=?",
                    (status, "\n".join(lines[-400:]), now(),
                     p["pdf_name"] if status == "done" else None, jid))
    # i file intermedi pesano: resta solo il PDF e le anteprime
    for sub in ("out/images", "out/upscaled"):
        shutil.rmtree(jdir / sub, ignore_errors=True)


def worker() -> None:
    while True:
        jid = _queue.get()
        try:
            run_job(jid)
        except Exception as e:  # pragma: no cover
            print(f"[worker] job {jid}: {e}", flush=True)


def cleanup_loop() -> None:
    while True:
        try:
            cutoff = (dt.datetime.now(dt.timezone.utc)
                      - dt.timedelta(days=RETENTION_DAYS)).isoformat(timespec="seconds")
            with db() as con:
                old = [r[0] for r in con.execute(
                    "SELECT id FROM jobs WHERE created_at < ? AND status IN "
                    "('done','failed')", (cutoff,))]
                for jid in old:
                    shutil.rmtree(JOBS_DIR / jid, ignore_errors=True)
                    con.execute("DELETE FROM jobs WHERE id=?", (jid,))
        except Exception as e:  # pragma: no cover
            print(f"[cleanup] {e}", flush=True)
        time.sleep(3600)


@app.on_event("startup")
def _startup() -> None:
    init_db()
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=cleanup_loop, daemon=True).start()


def safe_stem(name: str) -> str:
    stem = Path(name or "carta").stem
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._")
    return (stem or "carta")[:60]


def load_image(upload: UploadFile) -> Image.Image | str:
    data = upload.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        return "L'immagine supera i 30 MB."
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        return f"{upload.filename or 'Il file'} non è un'immagine leggibile."
    if img.width < 300 or img.height < 400:
        return "L'immagine è troppo piccola (servono almeno 300x400 px)."
    return img


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    u = require_user(request)
    with db() as con:
        jobs = con.execute("SELECT * FROM jobs WHERE user_id=? ORDER BY created_at DESC "
                           "LIMIT 30", (u["id"],)).fetchall()
    return render(request, "home.html", user=u, jobs=jobs, retention=RETENTION_DAYS)


@app.post("/jobs")
def create_job(request: Request,
               front: UploadFile = File(...),
               back: UploadFile | None = File(None),
               copies: int = Form(9), fill: str = Form(""),
               front_text: str = Form("NOT FOR SALE"),
               back_text: str = Form("NOT FOR SALE"),
               keep_front_border: str = Form(""), layout: str = Form("fronts-backs"),
               dpi: int = Form(1200), bleed: float = Form(1.0),
               printer_margin: float = Form(4.0), cut_lines: str = Form(""),
               csrf: str = Form("")):
    u = require_user(request)
    require_csrf(request, csrf)

    def fail(msg: str):
        flash(request, msg, "error")
        return redirect("/")

    if not 1 <= copies <= MAX_COPIES:
        return fail(f"Le copie devono essere tra 1 e {MAX_COPIES}.")
    if dpi not in (300, 600, 1200):
        return fail("Risoluzione non valida.")
    if not 0 <= bleed <= 3 or not 0 <= printer_margin <= 15:
        return fail("Abbondanza o margine fuori intervallo.")
    front_img = load_image(front)
    if isinstance(front_img, str):
        return fail(front_img)
    back_img = None
    if back is not None and back.filename:
        back_img = load_image(back)
        if isinstance(back_img, str):
            return fail(back_img)
    with db() as con:
        busy = con.execute("SELECT COUNT(*) FROM jobs WHERE user_id=? AND status IN "
                           "('queued','running')", (u["id"],)).fetchone()[0]
    if busy >= 3:
        return fail("Hai già 3 lavori in coda: aspetta che finiscano.")

    jid = secrets.token_hex(8)
    jdir = JOBS_DIR / jid
    jdir.mkdir(parents=True)
    stem = safe_stem(front.filename or "carta")
    front_img.save(jdir / f"{stem}.png")
    if back_img is not None:
        back_img.save(jdir / "_upload-back.png")
        back_file = "_upload-back.png"
    else:
        back_file = str(DEFAULT_BACK)
    per = 9
    final = copies if not fill else -(-copies // per) * per
    kind = "fronte-retro-alternato" if layout == "duplex" else "fronti-poi-retri"
    params = {
        "copies": copies, "fill": bool(fill), "front_text": front_text.strip()[:60],
        "back_text": back_text.strip()[:60], "keep_front_border": bool(keep_front_border),
        "duplex": layout == "duplex", "dpi": dpi, "bleed": bleed,
        "printer_margin": printer_margin, "cut_lines": bool(cut_lines),
        "back_file": back_file, "custom_back": back_img is not None,
        "final_copies": final, "stem": stem, "pdf_name": f"{stem}-{final}-{kind}.pdf",
    }
    with db() as con:
        con.execute("INSERT INTO jobs(id, user_id, title, status, params, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (jid, u["id"], stem, "queued", json.dumps(params), now()))
    _queue.put(jid)
    return redirect(f"/jobs/{jid}")


def get_job(request: Request, jid: str) -> tuple[sqlite3.Row, sqlite3.Row]:
    u = require_user(request)
    if not re.fullmatch(r"[0-9a-f]{16}", jid):
        raise Guard(Response("Lavoro non trovato", status_code=404))
    with db() as con:
        j = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if j is None or (j["user_id"] != u["id"] and not u["is_admin"]):
        raise Guard(Response("Lavoro non trovato", status_code=404))
    return u, j


def job_view(j: sqlite3.Row) -> dict:
    p = json.loads(j["params"])
    pos = None
    if j["status"] == "queued":
        with db() as con:
            pos = con.execute("SELECT COUNT(*) FROM jobs WHERE status IN "
                              "('queued','running') AND created_at <= ?",
                              (j["created_at"],)).fetchone()[0]
    return {"id": j["id"], "status": j["status"], "log": j["log"], "params": p,
            "title": j["title"], "created_at": j["created_at"],
            "finished_at": j["finished_at"], "pdf_name": j["pdf_name"], "position": pos,
            "sheets": p["final_copies"] // 9 + (1 if p["final_copies"] % 9 else 0)}


@app.get("/jobs/{jid}", response_class=HTMLResponse)
def job_page(request: Request, jid: str):
    u, j = get_job(request, jid)
    return render(request, "job.html", user=u, job=job_view(j))


@app.get("/jobs/{jid}/status")
def job_status(request: Request, jid: str):
    _u, j = get_job(request, jid)
    v = job_view(j)
    return JSONResponse({k: v[k] for k in ("status", "log", "position", "pdf_name")})


@app.get("/jobs/{jid}/pdf")
def job_pdf(request: Request, jid: str):
    _u, j = get_job(request, jid)
    pdf = JOBS_DIR / jid / "out" / "stampe-dfc.pdf"
    if j["status"] != "done" or not pdf.is_file():
        return Response("PDF non disponibile", status_code=404)
    return FileResponse(pdf, media_type="application/pdf", filename=j["pdf_name"])


@app.get("/jobs/{jid}/preview/{face}")
def job_preview(request: Request, jid: str, face: str):
    _u, j = get_job(request, jid)
    if face not in ("front", "back"):
        return Response(status_code=404)
    src = JOBS_DIR / jid / f"{json.loads(j['params'])['stem']}-{face}.png"
    thumb = JOBS_DIR / jid / f"thumb-{face}.jpg"
    if not src.is_file():
        return Response(status_code=404)
    if not thumb.is_file():
        with Image.open(src) as im:
            im = im.convert("RGB")
            im.thumbnail((500, 700))
            im.save(thumb, "JPEG", quality=85)
    return FileResponse(thumb, media_type="image/jpeg")


@app.post("/jobs/{jid}/delete")
def job_delete(request: Request, jid: str, csrf: str = Form("")):
    _u, j = get_job(request, jid)
    require_csrf(request, csrf)
    if j["status"] in ("queued", "running"):
        flash(request, "Il lavoro è ancora in corso.", "error")
        return redirect(f"/jobs/{jid}")
    with db() as con:
        con.execute("DELETE FROM jobs WHERE id=?", (jid,))
    shutil.rmtree(JOBS_DIR / jid, ignore_errors=True)
    flash(request, "Lavoro eliminato.")
    return redirect("/")
