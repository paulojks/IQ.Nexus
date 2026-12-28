"""IQ.NEXUS Market — painel de sinais para operação manual.

Somente biblioteca padrão do Python. Lê dados públicos, calcula indicadores,
registra sinais simulados e pode avisar no Telegram. Não conecta em corretora
e não executa ordens reais.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import struct
import threading
import zlib
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from market import TIMEFRAMES, analyze, fetch_candles, supported_assets

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("DB_PATH", ROOT / "database.db"))
SECRET = os.environ.get("APP_SECRET") or os.environ.get("JWT_SECRET") or secrets.token_hex(32)
TOKEN_HOURS = 24
DEFAULT_CONFIG = {
    "assets": ["EURUSD", "GBPUSD", "USDJPY", "BTCUSD"],
    "timeframe": "5m",
    "interval_seconds": 60,
    "simulation_minutes": 5,
    "min_score": 4,
    "telegram_token": "",
    "telegram_chat_id": "",
    "monitor_enabled": False,
}

_workers: dict[int, threading.Thread] = {}
_running: dict[int, bool] = {}
_last_cycle: dict[int, float] = {}
_alerted_stale: set[int] = set()
_login_fails: dict[str, list[float]] = {}
LOGIN_MAX_FAILS = 5
LOGIN_WINDOW = 15 * 60


def login_blocked(key: str) -> int:
    """Segundos restantes de bloqueio por tentativas repetidas (0 = livre)."""
    now = time.time()
    fails = [t for t in _login_fails.get(key, []) if now - t < LOGIN_WINDOW]
    _login_fails[key] = fails
    if len(fails) >= LOGIN_MAX_FAILS:
        return int(LOGIN_WINDOW - (now - fails[0])) + 1
    return 0


def login_failed(key: str) -> None:
    _login_fails.setdefault(key, []).append(time.time())
_logs: dict[int, list[str]] = {}
_lock = threading.Lock()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
USE_POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))


def make_icon(size: int) -> bytes:
    """Ícone PNG do app gerado sem dependências: gráfico amarelo em fundo escuro."""
    bg, yellow, green = (7, 11, 20), (245, 197, 24), (34, 197, 94)
    pts = [(10 / 64 * size, 44 / 64 * size), (24 / 64 * size, 30 / 64 * size),
           (34 / 64 * size, 38 / 64 * size), (52 / 64 * size, 16 / 64 * size)]
    width = max(3.0, 6 / 64 * size)
    def dist_segment(px, py, a, b):
        ax, ay = a; bx, by = b
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        return ((px - (ax + t * dx)) ** 2 + (py - (ay + t * dy)) ** 2) ** 0.5
    raw = bytearray()
    for y in range(size):
        raw.append(0)
        for x in range(size):
            color = bg
            if min(dist_segment(x, y, pts[i], pts[i + 1]) for i in range(3)) <= width / 2:
                color = yellow
            if ((x - pts[3][0]) ** 2 + (y - pts[3][1]) ** 2) ** 0.5 <= 5 / 64 * size:
                color = green
            raw += bytes(color)
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


def make_pdf(lines: list[str]) -> bytes:
    return make_report_pdf(lines)


def make_report_pdf(lines: list[str], rows: list | None = None) -> bytes:
    """Relatório profissional: faixa de título, resumo, tabela zebrada, rodapé."""
    def esc(text: str) -> str:
        return str(text).replace("\\", "/").replace("(", "[").replace(")", "]").encode("latin-1", "replace").decode("latin-1")

    title = lines[0] if lines else "IQ.NEXUS Market"
    subtitle = lines[1] if len(lines) > 1 else ""
    summary = lines[2] if len(lines) > 2 else ""
    body = lines[5:-2] if rows is None and len(lines) > 7 else []
    footer_note = lines[-1] if lines else ""

    per_page = 38
    if rows is not None:
        pages_data = [rows[i:i + per_page] for i in range(0, max(len(rows), 1), per_page)]
    else:
        pages_data = [body[i:i + per_page] for i in range(0, max(len(body), 1), per_page)]

    objects: list[bytes] = []

    def add(obj: bytes) -> int:
        objects.append(obj)
        return len(objects)

    font_id = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    font_bold_id = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")
    page_contents = []
    total_pages = len(pages_data)
    for pno, page in enumerate(pages_data, 1):
        c = []
        # faixa superior escura com título
        c.append("0.05 0.09 0.18 rg 0 762 595 80 re f")
        c.append("0.96 0.77 0.09 rg 0 758 595 4 re f")
        c.append(f"BT /F2 20 Tf 1 1 1 rg 40 800 Td ({esc(title)}) Tj ET")
        c.append(f"BT /F1 10 Tf 0.75 0.82 0.95 rg 40 782 Td ({esc(subtitle)}) Tj ET")
        if pno == 1 and summary:
            c.append("0.93 0.95 0.99 rg 40 712 515 34 re f")
            c.append(f"BT /F2 11 Tf 0.05 0.09 0.18 rg 52 724 Td ({esc(summary)}) Tj ET")
            y = 692
        else:
            y = 730
        # cabeçalho da tabela
        cols = [(40, "#"), (75, "Ativo"), (140, "TF"), (175, "Direcao"), (245, "Score"),
                (295, "Entrada"), (375, "Saida"), (455, "Var %"), (505, "Resultado")]
        c.append(f"0.10 0.16 0.30 rg 40 {y - 4} 515 20 re f")
        for x, label in cols:
            c.append(f"BT /F2 9 Tf 1 1 1 rg {x} {y + 2} Td ({label}) Tj ET")
        y -= 20
        for i, item in enumerate(page):
            if i % 2 == 0:
                c.append(f"0.97 0.98 1 rg 40 {y - 4} 515 16 re f")
            if rows is not None:
                r = item
                result = {"win": "acerto", "loss": "erro", "draw": "empate"}.get(r["result"], "em validade")
                vals = [str(r["id"]), r["asset"], r["timeframe"], r["direction"], str(r["score"]),
                        f"{r['entry_price']:.5f}", f"{r['exit_price']:.5f}" if r["exit_price"] is not None else "-",
                        f"{r['change_percent']:+.4f}" if r["change_percent"] is not None else "-", result]
            else:
                vals = [str(item)]
            for (x, _), val in zip(cols, vals):
                color = "0.10 0.10 0.10"
                if val == "acerto":
                    color = "0.05 0.55 0.25"
                elif val == "erro":
                    color = "0.80 0.15 0.15"
                elif val == "empate":
                    color = "0.45 0.45 0.45"
                elif val in ("COMPRA", "CALL"):
                    color = "0.05 0.55 0.25"
                elif val in ("VENDA", "PUT"):
                    color = "0.80 0.15 0.15"
                c.append(f"BT /F1 9 Tf {color} rg {x} {y} Td ({esc(val)}) Tj ET")
            y -= 16
        # rodapé
        c.append("0.85 0.88 0.94 rg 40 44 515 1 re f")
        c.append(f"BT /F1 8 Tf 0.40 0.45 0.55 rg 40 32 Td ({esc(footer_note[:110])}) Tj ET")
        c.append(f"BT /F1 8 Tf 0.40 0.45 0.55 rg 500 32 Td (Pagina {pno} de {total_pages}) Tj ET")
        stream = "\n".join(c).encode("latin-1", "replace")
        page_contents.append(add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream"))
    pages_id_placeholder = len(objects) + len(page_contents) + 1
    final_page_ids = []
    for content_id in page_contents:
        pid = add(f"<< /Type /Page /Parent {pages_id_placeholder} 0 R /MediaBox [0 0 595 842] /Contents {content_id} 0 R /Resources << /Font << /F1 {font_id} 0 R /F2 {font_bold_id} 0 R >> >> >>".encode())
        final_page_ids.append(pid)
    kids = " ".join(f"{pid} 0 R" for pid in final_page_ids)
    pages_id = add(f"<< /Type /Pages /Kids [{kids}] /Count {len(final_page_ids)} >>".encode())
    catalog_id = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode())
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return bytes(out)


class _Cursor:
    def __init__(self, cursor, lastrowid=None):
        self._cursor = cursor
        self.lastrowid = lastrowid
        self.rowcount = cursor.rowcount

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor.fetchall())


class _Connection:
    """Mesma interface para SQLite (local) e Postgres (DATABASE_URL, persistente)."""

    def __init__(self):
        if USE_POSTGRES:
            import psycopg
            from psycopg.rows import dict_row
            self._conn = psycopg.connect(DATABASE_URL, row_factory=dict_row, autocommit=False)
        else:
            DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(DB_PATH)
            self._conn.row_factory = sqlite3.Row

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type:
                self._conn.rollback()
            else:
                self._conn.commit()
        finally:
            self._conn.close()
        return False

    def execute(self, sql: str, params=()):
        if USE_POSTGRES:
            sql_pg = sql.replace("?", "%s")
            sql_pg = sql_pg.replace("INSERT OR REPLACE INTO user_config(user_id, config_json) VALUES(%s,%s)",
                                    "INSERT INTO user_config(user_id, config_json) VALUES(%s,%s) "
                                    "ON CONFLICT (user_id) DO UPDATE SET config_json=EXCLUDED.config_json")
            sql_pg = re.sub(r"INSERT OR REPLACE INTO settings\(key,value\) VALUES\((.+)\)",
                            r"INSERT INTO settings(key,value) VALUES(\1) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value",
                            sql_pg)
            cursor = self._conn.cursor()
            if sql_pg.lstrip().upper().startswith("INSERT INTO USERS") or \
               sql_pg.lstrip().upper().startswith("INSERT INTO PAPER_OPERATIONS"):
                cursor.execute(sql_pg + " RETURNING id", params)
                row = cursor.fetchone()
                return _Cursor(cursor, lastrowid=row["id"] if row else None)
            cursor.execute(sql_pg, params)
            return _Cursor(cursor)
        return self._conn.execute(sql, params)

    def executescript(self, script: str):
        if USE_POSTGRES:
            script = script.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
            with self._conn.cursor() as cursor:
                cursor.execute(script)
        else:
            self._conn.executescript(script)


def db() -> _Connection:
    return _Connection()


def init_db() -> None:
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            created_at TEXT NOT NULL,
            is_admin INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'approved'
        );
        CREATE TABLE IF NOT EXISTS user_config (
            user_id INTEGER PRIMARY KEY,
            config_json TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS paper_operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            asset TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            direction TEXT NOT NULL,
            score INTEGER NOT NULL,
            entry_price REAL NOT NULL,
            exit_price REAL,
            entry_time TEXT NOT NULL,
            exit_time TEXT NOT NULL,
            result TEXT,
            change_percent REAL,
            reasons_json TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS journal (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            asset TEXT NOT NULL,
            direction TEXT NOT NULL,
            amount REAL NOT NULL,
            result TEXT NOT NULL,
            profit REAL NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS price_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            asset TEXT NOT NULL,
            condition TEXT NOT NULL,
            price REAL NOT NULL,
            created_at TEXT NOT NULL,
            triggered_at TEXT
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS password_resets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            token_hash TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        """)
        if USE_POSTGRES:
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin INTEGER NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'approved'")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS reset_requested_at TEXT")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS plan TEXT NOT NULL DEFAULT 'starter'")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS plan_expires_at TEXT")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS expiry_alerted_on TEXT")
        else:
            columns = [r[1] for r in conn.execute("PRAGMA table_info(users)")]
            if "is_admin" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
            if "status" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN status TEXT NOT NULL DEFAULT 'approved'")
            if "reset_requested_at" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN reset_requested_at TEXT")
            if "plan" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN plan TEXT NOT NULL DEFAULT 'starter'")
            if "plan_expires_at" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN plan_expires_at TEXT")
            if "expiry_alerted_on" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN expiry_alerted_on TEXT")
        admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
        if admin_email:
            conn.execute("UPDATE users SET is_admin=1, status='approved', plan='elite' WHERE email=?", (admin_email,))


def hash_password(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000).hex()


def make_token(user_id: int, email: str) -> str:
    payload = {"user_id": user_id, "email": email, "exp": int(time.time()) + TOKEN_HOURS * 3600}
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    signature = hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{signature}"


def verify_token(token: str) -> dict | None:
    try:
        body, signature = token.split(".", 1)
        expected = hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return payload if payload["exp"] > time.time() else None
    except Exception:
        return None


def get_config(user_id: int) -> dict:
    with db() as conn:
        row = conn.execute("SELECT config_json FROM user_config WHERE user_id=?", (user_id,)).fetchone()
    config = dict(DEFAULT_CONFIG)
    if row:
        config.update(json.loads(row["config_json"]))
    return config


def save_config(user_id: int, config: dict) -> dict:
    clean = dict(DEFAULT_CONFIG)
    clean.update({k: config[k] for k in DEFAULT_CONFIG if k in config})
    clean["assets"] = [a.upper().replace("/", "") for a in clean["assets"] if a.upper().replace("/", "") in supported_assets()][:10]
    if not clean["assets"]:
        clean["assets"] = DEFAULT_CONFIG["assets"]
    if clean["timeframe"] not in TIMEFRAMES:
        clean["timeframe"] = "5m"
    clean["interval_seconds"] = max(30, min(3600, int(clean["interval_seconds"])))
    clean["simulation_minutes"] = max(1, min(1440, int(clean["simulation_minutes"])))
    clean["min_score"] = max(3, min(7, int(clean["min_score"])))
    clean = apply_plan(user_id, clean)
    with db() as conn:
        conn.execute("INSERT OR REPLACE INTO user_config(user_id, config_json) VALUES(?,?)", (user_id, json.dumps(clean)))
    return clean


def public_config(config: dict) -> dict:
    result = dict(config)
    result["telegram_token_set"] = bool(result.pop("telegram_token", ""))
    return result


PLANS = {
    "starter": {"crypto": False, "timeframes": ["5m", "15m"], "custom_score": False},
    "pro": {"crypto": True, "timeframes": None, "custom_score": False},
    "elite": {"crypto": True, "timeframes": None, "custom_score": True},
}
CRYPTO_ASSETS = {"BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD", "DOGEUSD", "ADAUSD", "LTCUSD"}


def user_plan(user_id: int) -> str:
    with db() as conn:
        row = conn.execute("SELECT plan, is_admin FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        return "starter"
    if row["is_admin"]:
        return "elite"
    return row["plan"] if row["plan"] in PLANS else "starter"


def apply_plan(user_id: int, config: dict) -> dict:
    rules = PLANS[user_plan(user_id)]
    if not rules["crypto"]:
        config["assets"] = [a for a in config["assets"] if a not in CRYPTO_ASSETS] or ["EURUSD"]
    if rules["timeframes"] and config["timeframe"] not in rules["timeframes"]:
        config["timeframe"] = "5m"
    if not rules["custom_score"]:
        config["min_score"] = 3
    return config


def add_log(user_id: int, message: str) -> None:
    from datetime import timedelta
    stamp = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%H:%M:%S")
    with _lock:
        _logs.setdefault(user_id, []).append(f"[{stamp}] {message}")
        _logs[user_id] = _logs[user_id][-200:]


def send_telegram(config: dict, text: str) -> None:
    token, chat_id = config.get("telegram_token"), config.get("telegram_chat_id")
    if not token or not chat_id:
        return
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=data)
    with urllib.request.urlopen(request, timeout=15) as response:
        response.read()


def make_backup() -> tuple[bytes, dict]:
    """Dump JSON de todas as tabelas, para restaurar em caso de perda do banco."""
    tables = ["users", "user_config", "paper_operations", "settings", "price_alerts", "journal"]
    assert all(t in {"users", "user_config", "paper_operations", "settings", "price_alerts", "journal"} for t in tables)
    dump = {"generated_at": now_iso(), "tables": {}}
    counts = {}
    with db() as conn:
        for table in tables:
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            clean = []
            for r in rows:
                row = dict(r)
                row.pop("password_hash", None)
                row.pop("salt", None)
                if table == "user_config":
                    try:
                        cfg = json.loads(row.get("config_json") or "{}")
                        cfg.pop("telegram_token", None)
                        row["config_json"] = json.dumps(cfg)
                    except Exception:
                        row["config_json"] = "{}"
                clean.append(row)
            dump["tables"][table] = clean
            counts[table] = len(rows)
    return json.dumps(dump, ensure_ascii=False, default=str).encode(), counts


def send_telegram_document(config: dict, filename: str, content: bytes, caption: str) -> None:
    token, chat_id = config.get("telegram_token"), config.get("telegram_chat_id")
    if not token or not chat_id:
        return
    boundary = "----iqnexusbackup"
    body = b""
    for name, value in (("chat_id", str(chat_id)), ("caption", caption)):
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; "
             f"filename=\"{filename}\"\r\nContent-Type: application/json\r\n\r\n").encode()
    body += content + f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendDocument", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        response.read()


_backup_sent_on = ""


def daily_backup() -> None:
    """Uma vez por dia, envia o backup do banco para o Telegram dos ADMs."""
    global _backup_sent_on
    today = datetime.now(timezone.utc).date().isoformat()
    if _backup_sent_on == today or get_setting("last_backup_on") == today:
        _backup_sent_on = today
        return
    _backup_sent_on = today
    content, counts = make_backup()
    with db() as conn:
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('last_backup_on',?)", (today,))
        admins = conn.execute("SELECT id FROM users WHERE is_admin=1").fetchall()
    caption = (f"💾 Backup diário do IQ.NEXUS Market ({today})\n"
               f"Usuários: {counts['users']} · Sinais: {counts['paper_operations']} · "
               f"Tamanho: {len(content) // 1024} KB\nGuarde este arquivo: ele restaura contas e histórico.")
    for admin in admins:
        try:
            config = get_config(admin["id"])
            channel = get_setting("channel_admin")
            if channel:
                config = dict(config)
                config["telegram_chat_id"] = channel
            send_telegram_document(config, f"iq-nexus-backup-{today}.json", content, caption)
        except Exception as exc:
            print(f"Backup não enviado ao ADM {admin['id']}: {exc}")


def notify_admins(text: str) -> None:
    try:
        with db() as conn:
            admins = conn.execute("SELECT id FROM users WHERE is_admin=1").fetchall()
        for admin in admins:
            try:
                config = get_config(admin["id"])
                if not send_to_channel(config, "channel_admin", text):
                    send_telegram(config, text)
            except Exception:
                pass
    except Exception:
        pass


PLAN_PRICES = {"starter": 47, "pro": 97, "elite": 197}


def get_setting(key: str, default: str = "") -> str:
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else os.environ.get(key.upper(), default)


def send_to_channel(config: dict, channel_key: str, text: str) -> bool:
    """Envia para um canal do Telegram configurado na Administracao, se houver."""
    channel = get_setting(channel_key)
    if not channel:
        return False
    cfg = dict(config)
    cfg["telegram_chat_id"] = channel
    send_telegram(cfg, text)
    return True


def route_signal(config: dict, asset: str, message: str) -> None:
    """Sinal vai para o canal do plano: Starter sem cripto; Pro/Elite com tudo.
    Sem canais configurados, cai no Telegram pessoal do dono do monitor."""
    sent = False
    try:
        if asset not in CRYPTO_ASSETS:
            sent = send_to_channel(config, "channel_starter", message) or sent
        sent = send_to_channel(config, "channel_pro", message) or sent
    except Exception:
        sent = False
    if not sent:
        send_telegram(config, message)


def official_owner_id() -> int:
    with db() as conn:
        row = conn.execute("SELECT id FROM users WHERE is_admin=1 ORDER BY id LIMIT 1").fetchone()
    return row["id"] if row else 0


def is_admin(user_id: int) -> bool:
    with db() as conn:
        row = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
    return bool(row and row["is_admin"])


def subscription_expired(user_id: int) -> bool:
    with db() as conn:
        row = conn.execute("SELECT is_admin, plan_expires_at FROM users WHERE id=?", (user_id,)).fetchone()
    if not row or row["is_admin"] or not row["plan_expires_at"]:
        return False
    return row["plan_expires_at"] < now_iso()


def settle_due(user_id: int) -> None:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM paper_operations WHERE user_id=? AND result IS NULL AND exit_time<=?",
            (user_id, now_iso()),
        ).fetchall()
    for row in rows:
        try:
            candles = fetch_candles(row["asset"], row["timeframe"], force=True)
            exit_price = candles[-1]["close"]
            change = (exit_price / row["entry_price"] - 1) * 100
            if abs(change) < 0.0005:
                result = "draw"
            else:
                won = change > 0 if row["direction"] in ("CALL", "COMPRA") else change < 0
                result = "win" if won else "loss"
            with db() as conn:
                conn.execute("UPDATE paper_operations SET exit_price=?, result=?, change_percent=? WHERE id=?",
                             (exit_price, result, change, row["id"]))
            add_log(user_id, f"Simulação #{row['id']} {row['asset']} {row['direction']}: {result} ({change:+.4f}%)")
        except Exception as exc:
            add_log(user_id, f"Erro ao conferir sinal #{row['id']}: {exc}")


def worker(user_id: int) -> None:
    _running[user_id] = True
    add_log(user_id, "Monitor de sinais iniciado")
    last_signal: dict[str, float] = {}
    try:
        with db() as conn:
            rows = conn.execute(
                "SELECT asset, MAX(entry_time) AS last FROM paper_operations WHERE user_id=? GROUP BY asset",
                (user_id,)).fetchall()
        for r in rows:
            if r["last"]:
                last_signal[r["asset"]] = datetime.fromisoformat(r["last"]).timestamp()
    except Exception:
        pass
    error_streak = 0
    stale_warned: set[str] = set()
    frozen: dict[str, tuple[float, int]] = {}
    try:
        while _running.get(user_id):
            _last_cycle[user_id] = time.time()
            if subscription_expired(user_id):
                add_log(user_id, "Assinatura vencida: monitor pausado até a renovação.")
                for _ in range(300):
                    if not _running.get(user_id):
                        break
                    time.sleep(1)
                continue
            config = apply_plan(user_id, get_config(user_id))
            settle_due(user_id)
            for asset in config["assets"]:
                if not _running.get(user_id):
                    break
                try:
                    analysis = analyze(asset, config["timeframe"])
                    tf_minutes = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}.get(config["timeframe"], 5)
                    candle_age = time.time() - analysis.candle_time
                    if candle_age > (2 * tf_minutes + 5) * 60:
                        if asset not in stale_warned:
                            stale_warned.add(asset)
                            add_log(user_id, f"{asset}: mercado fechado ou dado parado (candle de {int(candle_age // 60)} min atrás) — sinais suspensos até o dado voltar.")
                        continue
                    last_price, repeats = frozen.get(asset, (0.0, 0))
                    repeats = repeats + 1 if analysis.price == last_price else 0
                    frozen[asset] = (analysis.price, repeats)
                    if repeats >= 4:
                        if asset not in stale_warned:
                            stale_warned.add(asset)
                            add_log(user_id, f"{asset}: preço congelado em {analysis.price:.5f} há {repeats + 1} ciclos (mercado fechado?) — sinais suspensos até o preço voltar a andar.")
                        continue
                    stale_warned.discard(asset)
                    add_log(user_id, f"{asset} {config['timeframe']}: {analysis.price:.5f} | score {analysis.score:+d} | {analysis.direction} | RSI {analysis.rsi:.1f}")
                    if analysis.direction == "NEUTRO" and abs(analysis.score) >= config["min_score"]:
                        motivos = [r for r in analysis.reasons if "bloqueado" in r or "contra" in r or "ADX" in r]
                        add_log(user_id, f"{asset}: score {analysis.score:+d} sem sinal — {' '.join(motivos) if motivos else 'filtro de confluência/tendência'}")
                    cooldown = config["simulation_minutes"] * 60
                    if analysis.direction != "NEUTRO" and abs(analysis.score) >= config["min_score"] and time.time() - last_signal.get(asset, 0) >= cooldown:
                        last_signal[asset] = time.time()
                        entry = datetime.now(timezone.utc)
                        exit_at = entry.timestamp() + config["simulation_minutes"] * 60
                        with db() as conn:
                            cursor = conn.execute(
                                """INSERT INTO paper_operations(user_id,asset,timeframe,direction,score,entry_price,entry_time,exit_time,reasons_json)
                                   VALUES(?,?,?,?,?,?,?,?,?)""",
                                (user_id, asset, config["timeframe"], analysis.direction, analysis.score, analysis.price,
                                 entry.isoformat(), datetime.fromtimestamp(exit_at, timezone.utc).isoformat(), json.dumps(analysis.reasons)),
                            )
                            op_id = cursor.lastrowid
                        arrow = "🟢" if analysis.direction == "COMPRA" else "🔴"
                        message = (f"{arrow} IQ.NEXUS — SINAL #{op_id}\n"
                                   f"Ativo: {asset} | Timeframe: {config['timeframe']}\n"
                                   f"Direção: {analysis.direction} | Força: {analysis.confidence} (score {analysis.score:+d})\n"
                                   f"Preço de referência: {analysis.price:.5f}\n"
                                   f"Validade: {config['simulation_minutes']} min\n"
                                   f"RSI {analysis.rsi:.1f}\n" + "\n".join("• " + r for r in analysis.reasons) +
                                   "\n⚠️ Sinal gerado por indicadores. Opere por sua conta e risco; não há garantia de resultado.")
                        add_log(user_id, message.replace("\n", " | "))
                        try:
                            route_signal(config, asset, message)
                        except Exception as exc:
                            add_log(user_id, f"Telegram não enviado: {exc}")
                except Exception as exc:
                    error_streak += 1
                    add_log(user_id, f"Erro em {asset}: {exc}")
                    if error_streak == 10:
                        alert = "⚠️ IQ.NEXUS: o monitor encontrou erros repetidos ao buscar dados. Ele continua tentando; se persistir, verifique a fonte de dados."
                        try:
                            send_telegram(config, alert)
                        except Exception:
                            pass
                        notify_admins(alert + f" (usuário {user_id})")
                else:
                    error_streak = 0
            for _ in range(config["interval_seconds"]):
                if not _running.get(user_id):
                    break
                time.sleep(1)
    finally:
        was_enabled = False
        try:
            was_enabled = bool(get_config(user_id).get("monitor_enabled"))
        except Exception:
            pass
        _running[user_id] = False
        add_log(user_id, "Monitor parado")
        if was_enabled:
            alert = "🚨 IQ.NEXUS: o monitor de sinais parou inesperadamente. Tentando religar automaticamente."
            try:
                send_telegram(get_config(user_id), alert)
            except Exception:
                pass
            notify_admins(alert + f" (usuário {user_id})")


class Handler(BaseHTTPRequestHandler):
    server_version = "IQNexusMarket"
    sys_version = ""

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        super().end_headers()

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} - {fmt % args}")

    def send_json(self, status: int, payload: dict | list) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 65536:
            raise ValueError("Corpo da requisição muito grande.")
        data = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("JSON inválido.")
        return data

    def auth_user(self) -> dict | None:
        header = self.headers.get("Authorization", "")
        return verify_token(header.removeprefix("Bearer ").strip()) if header.startswith("Bearer ") else None

    def require_user(self) -> dict | None:
        user = self.auth_user()
        if not user:
            self.send_json(401, {"detail": "Sessão expirada. Faça login novamente."})
            return None
        with db() as conn:
            row = conn.execute("SELECT status, is_admin, plan_expires_at FROM users WHERE id=?", (user["user_id"],)).fetchone()
        if not row:
            self.send_json(401, {"detail": "Sessão expirada. Faça login novamente."})
            return None
        if row["status"] != "approved":
            detail = ("Seu cadastro aguarda autorização do administrador." if row["status"] == "pending"
                      else "Seu acesso não foi autorizado. Fale com o administrador.")
            self.send_json(403, {"detail": detail})
            return None
        if not row["is_admin"] and row["plan_expires_at"] and row["plan_expires_at"] < now_iso():
            self.send_json(403, {"detail": "Sua assinatura venceu. Renove pelo Pix para voltar a acessar o painel."})
            return None
        return user

    def do_HEAD(self):
        # Monitores de uptime (UptimeRobot etc.) usam HEAD; responder como o GET, sem corpo.
        if urllib.parse.urlparse(self.path).path in ("/", "/index.html", "/api/health"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def send_file(self, body: bytes, content_type: str, filename: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, query = parsed.path, urllib.parse.parse_qs(parsed.query)
        try:
            if path in ("/manifest.json", "/sw.js"):
                name = path.lstrip("/")
                body = (ROOT / "static" / name).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/manifest+json" if name.endswith(".json") else "text/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path in ("/icon-192.png", "/icon-512.png"):
                return self.send_file(make_icon(int(path.split("-")[1].split(".")[0])), "image/png", path.lstrip("/"))
            if path in ("/", "/index.html"):
                body = (ROOT / "static" / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body); return
            if path == "/api/health":
                return self.send_json(200, {"status": "healthy", "mode": "signals-for-manual-trading", "assets": supported_assets()})
            if path == "/api/public/announcement":
                return self.send_json(200, {"announcement": get_setting("announcement", "")})
            if path == "/api/public/stats":
                with db() as conn:
                    rows = conn.execute("""SELECT o.result, COUNT(*) AS n FROM paper_operations o
                        JOIN users u ON u.id=o.user_id WHERE u.is_admin=1 GROUP BY o.result""").fetchall()
                wins = sum(r["n"] for r in rows if r["result"] == "win")
                losses = sum(r["n"] for r in rows if r["result"] == "loss")
                total = sum(r["n"] for r in rows)
                decided = wins + losses
                return self.send_json(200, {"total": total, "wins": wins, "losses": losses,
                                            "accuracy": round(wins / decided * 100, 1) if decided else None})
            if path == "/api/public/payment":
                return self.send_json(200, {"pix_key": get_setting("pix_key"), "pix_name": get_setting("pix_name"),
                                            "prices": PLAN_PRICES})
            user = self.require_user()
            if not user: return
            user_id = user["user_id"]
            if path == "/api/calendar":
                return self.send_json(200, {"events": economic_calendar()})
            if path == "/api/config":
                return self.send_json(200, public_config(get_config(user_id)))
            if path == "/api/me":
                with db() as conn:
                    row = conn.execute("SELECT id,email,is_admin,created_at,plan FROM users WHERE id=?", (user_id,)).fetchone()
                if not row:
                    return self.send_json(404, {"detail": "Usuário não encontrado."})
                plan = user_plan(user_id)
                rules = PLANS[plan]
                assets = supported_assets() if rules["crypto"] else [a for a in supported_assets() if a not in CRYPTO_ASSETS]
                return self.send_json(200, {"user_id": row["id"], "email": row["email"],
                                            "is_admin": bool(row["is_admin"]), "created_at": row["created_at"], "plan": plan,
                                            "assets": assets, "timeframes": rules["timeframes"], "invite_link": get_setting("invite_starter" if plan == "starter" else "invite_pro")})
            if path == "/api/admin/users":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                    if not me or not me["is_admin"]:
                        return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                    rows = conn.execute("""SELECT u.id,u.email,u.is_admin,u.status,u.created_at,u.reset_requested_at,u.plan,u.plan_expires_at,
                        (SELECT COUNT(*) FROM paper_operations p WHERE p.user_id=u.id) operations
                        FROM users u ORDER BY CASE WHEN u.status='pending' THEN 0 ELSE 1 END, u.id""").fetchall()
                return self.send_json(200, [{"user_id": r["id"], "email": r["email"], "is_admin": bool(r["is_admin"]),
                                             "status": r["status"], "created_at": r["created_at"], "reset_requested_at": r["reset_requested_at"], "plan": r["plan"], "plan_expires_at": r["plan_expires_at"],
                                             "operations": r["operations"]} for r in rows])
            if path == "/api/admin/settings":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                    if not me or not me["is_admin"]:
                        return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                return self.send_json(200, {k: get_setting(k) for k in
                    ("pix_key", "pix_name", "channel_admin", "channel_starter", "channel_pro", "invite_starter", "invite_pro")})
            if path == "/api/analysis":
                asset = query.get("asset", ["EURUSD"])[0]
                timeframe = query.get("timeframe", ["5m"])[0]
                rules = PLANS[user_plan(user_id)]
                if asset in CRYPTO_ASSETS and not rules["crypto"]:
                    return self.send_json(403, {"detail": "Cripto em tempo real está disponível a partir do plano Pro."})
                if rules["timeframes"] and timeframe not in rules["timeframes"]:
                    return self.send_json(403, {"detail": "No plano Starter os timeframes são 5m e 15m. Todos os timeframes estão no plano Pro."})
                return self.send_json(200, analyze(asset, timeframe).public())
            if path == "/api/monitor/status":
                if not is_admin(user_id):
                    return self.send_json(200, {"running": False, "logs": []})
                settle_due(user_id)
                return self.send_json(200, {"running": _running.get(user_id, False), "logs": _logs.get(user_id, [])[-60:]})
            if path == "/api/operations":
                owner = official_owner_id()
                settle_due(owner)
                try:
                    limit = max(1, min(2000, int(query.get("limit", ["100"])[0])))
                except ValueError:
                    limit = 100
                with db() as conn:
                    rows = conn.execute("SELECT * FROM paper_operations WHERE user_id=? ORDER BY id DESC LIMIT ?", (owner, limit)).fetchall()
                out = [dict(r) for r in rows]
                if not PLANS[user_plan(user_id)]["crypto"]:
                    out = [r for r in out if r["asset"] not in CRYPTO_ASSETS]
                return self.send_json(200, out)
            if path == "/api/admin/backup":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                if not me or not me["is_admin"]:
                    return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                content, _ = make_backup()
                return self.send_file(content, "application/json",
                                      f"iq-nexus-backup-{datetime.now(timezone.utc).date().isoformat()}.json")
            if path in ("/api/operations/export.csv", "/api/operations/export.pdf"):
                settle_due(user_id)
                with db() as conn:
                    rows = conn.execute("SELECT * FROM paper_operations WHERE user_id=? ORDER BY id", (user_id,)).fetchall()
                stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                if path.endswith(".csv"):
                    lines = ["id;ativo;timeframe;direcao;score;entrada;saida;variacao_pct;resultado;inicio;fim"]
                    for r in rows:
                        result = {"win": "acerto", "loss": "erro"}.get(r["result"], "em validade")
                        lines.append(";".join(str(x) for x in [r["id"], r["asset"], r["timeframe"], r["direction"], r["score"],
                                     r["entry_price"], r["exit_price"] if r["exit_price"] is not None else "",
                                     r["change_percent"] if r["change_percent"] is not None else "", result,
                                     r["entry_time"], r["exit_time"]]))
                    return self.send_file(("﻿" + "\n".join(lines)).encode("utf-8"), "text/csv; charset=utf-8",
                                          f"iq-nexus-sinais-{stamp}.csv")
                wins = sum(1 for r in rows if r["result"] == "win")
                losses = sum(1 for r in rows if r["result"] == "loss")
                closed = wins + losses
                lines = ["IQ.NEXUS Market - Historico de sinais", f"Exportado em {stamp} (UTC)",
                         f"Sinais: {len(rows)} | Acertos: {wins} | Erros: {losses} | "
                         f"Assertividade: {round(wins / closed * 100, 1) if closed else 0}%", "",
                         f"{'#':>5} {'Ativo':<8} {'TF':<4} {'Direcao':<8} {'Score':>5} {'Entrada':>12} {'Saida':>12} {'Var%':>9}  Resultado"]
                for r in rows:
                    result = {"win": "acerto", "loss": "erro"}.get(r["result"], "em validade")
                    lines.append(f"{r['id']:>5} {r['asset']:<8} {r['timeframe']:<4} {r['direction']:<8} {r['score']:>5} "
                                 f"{r['entry_price']:>12} {str(r['exit_price'] if r['exit_price'] is not None else '-'):>12} "
                                 f"{(f"{r['change_percent']:.4f}" if r['change_percent'] is not None else '-'):>9}  {result}")
                lines += ["", "Sinais gerados por indicadores tecnicos. Nao ha garantia de resultado."]
                return self.send_file(make_report_pdf(lines, rows=[dict(r) for r in rows]), "application/pdf", f"iq-nexus-sinais-{stamp}.pdf")
            if path == "/api/journal":
                with db() as conn:
                    rows = conn.execute("SELECT * FROM journal WHERE user_id=? ORDER BY id DESC LIMIT 100",
                                        (user_id,)).fetchall()
                entries = [dict(r) for r in rows]
                wins = sum(1 for e in entries if e["result"] == "win")
                losses = sum(1 for e in entries if e["result"] == "loss")
                total = len(entries)
                decided = wins + losses
                return self.send_json(200, {"entries": entries, "total": total, "wins": wins,
                                            "losses": losses, "draws": total - decided,
                                            "winrate": round(wins / decided * 100, 1) if decided else 0,
                                            "profit": round(sum(e["profit"] for e in entries), 2)})
            if path == "/api/alerts":
                with db() as conn:
                    rows = conn.execute("SELECT * FROM price_alerts WHERE user_id=? ORDER BY id DESC LIMIT 50",
                                        (user_id,)).fetchall()
                return self.send_json(200, [dict(r) for r in rows])
            if path == "/api/operations/stats":
                owner = official_owner_id()
                settle_due(owner)
                crypto_filter = "" if PLANS[user_plan(user_id)]["crypto"] else " AND asset NOT IN ('BTCUSD','ETHUSD','SOLUSD','XRPUSD','DOGEUSD','ADAUSD','LTCUSD')"
                with db() as conn:
                    row = conn.execute(
                        "SELECT COUNT(*) total, "
                        "SUM(CASE WHEN result='win' THEN 1 ELSE 0 END) wins, "
                        "SUM(CASE WHEN result='loss' THEN 1 ELSE 0 END) losses, "
                        "SUM(CASE WHEN result='draw' THEN 1 ELSE 0 END) draws, "
                        "SUM(CASE WHEN result IS NULL THEN 1 ELSE 0 END) open "
                        "FROM paper_operations WHERE user_id=?" + crypto_filter, (owner,)).fetchone()
                total, wins, losses, draws, open_ops = row["total"] or 0, row["wins"] or 0, row["losses"] or 0, row["draws"] or 0, row["open"] or 0
                closed = wins + losses
                def breakdown(column):
                    assert column in {"asset", "ABS(score)", "direction"}
                    with db() as conn:
                        rows = conn.execute(
                            f"SELECT {column} AS label, COUNT(*) total, "
                            "SUM(CASE WHEN result='win' THEN 1 ELSE 0 END) wins, "
                            "SUM(CASE WHEN result='loss' THEN 1 ELSE 0 END) losses, "
                            "SUM(CASE WHEN result='draw' THEN 1 ELSE 0 END) draws, "
                            "SUM(CASE WHEN result IS NULL THEN 1 ELSE 0 END) open "
                            "FROM paper_operations WHERE user_id=?" + crypto_filter +
                            f" GROUP BY {column} ORDER BY total DESC", (owner,)).fetchall()
                    out = []
                    for r in rows:
                        w, l = r["wins"] or 0, r["losses"] or 0
                        out.append({"label": str(r["label"]), "total": r["total"] or 0, "wins": w, "losses": l, "draws": r["draws"] or 0,
                                    "open": r["open"] or 0, "winrate": round(w / (w + l) * 100, 1) if (w + l) else 0})
                    return out
                return self.send_json(200, {"total": total, "wins": wins, "losses": losses, "draws": draws, "open": open_ops,
                                            "winrate": round(wins / closed * 100, 1) if closed else 0,
                                            "by_asset": breakdown("asset"),
                                            "by_score": breakdown("ABS(score)"),
                                            "by_direction": breakdown("direction")})
            return self.send_json(404, {"detail": "Rota não encontrada"})
        except Exception as exc:
            print(f"Erro interno: {type(exc).__name__}: {exc}"); return self.send_json(500, {"detail": "Erro interno. Tente novamente em instantes."})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            body = self.read_json() if int(self.headers.get("Content-Length") or 0) else {}
            if path in ("/api/auth/register", "/api/auth/login"):
                email = str(body.get("email", "")).strip().lower()
                password = str(body.get("password", ""))
                if not re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}", email) or len(password) < 8 or len(password) > 200:
                    return self.send_json(400, {"detail": "Use um e-mail válido e senha com pelo menos 8 caracteres."})
                if path.endswith("register"):
                    salt = os.urandom(32)
                    try:
                        with db() as conn:
                            is_admin = 1 if email == os.environ.get("ADMIN_EMAIL", "").strip().lower() else 0
                            status = "approved" if is_admin else "pending"
                            desired = str(body.get("plan", "starter"))
                            if desired not in PLAN_PRICES:
                                desired = "starter"
                            cursor = conn.execute("INSERT INTO users(email,password_hash,salt,created_at,is_admin,status,plan) VALUES(?,?,?,?,?,?,?)",
                                                  (email, hash_password(password, salt), salt.hex(), now_iso(), is_admin, status, desired))
                            user_id = cursor.lastrowid
                            record_security_event("register", email)
                            if status == "pending":
                                notify_admins(f"👤 Novo cadastro pendente no IQ.NEXUS Market: {email} — plano {desired.capitalize()} (R$ {PLAN_PRICES[desired]}/mês). Confirme o Pix e autorize na aba Administração.")
                                return self.send_json(201, {"message": "Cadastro recebido! Aguarde a autorização do administrador para acessar o painel.",
                                                            "status": "pending"})
                    except Exception as exc:
                        if "unique" in str(exc).lower() or "integrity" in type(exc).__name__.lower():
                            return self.send_json(201, {"message": "Cadastro recebido! Aguarde a autorização do administrador para acessar o painel.",
                                                        "status": "pending"})
                        raise
                else:
                    ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
                    key = f"{email}|{ip}"
                    blocked = login_blocked(key)
                    if blocked:
                        return self.send_json(429, {"detail": f"Muitas tentativas. Aguarde {max(1, blocked // 60)} minuto(s) e tente de novo."})
                    with db() as conn:
                        row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
                    if not row or not hmac.compare_digest(hash_password(password, bytes.fromhex(row["salt"])), row["password_hash"]):
                        login_failed(key)
                        record_security_event("login_failed", email, ip)
                        return self.send_json(401, {"detail": "E-mail ou senha incorretos."})
                    _login_fails.pop(key, None)
                    if row["is_admin"]:
                        record_security_event("admin_login", email, ip)
                        notify_admins(f"🔐 Login de administrador no IQ.NEXUS Market: {email} (IP {ip}). Se não foi você, troque a senha agora.")
                    if row["status"] == "pending":
                        return self.send_json(403, {"detail": "Seu cadastro ainda aguarda autorização do administrador."})
                    if row["status"] != "approved":
                        return self.send_json(403, {"detail": "Seu acesso não foi autorizado. Fale com o administrador."})
                    if not row["is_admin"] and row["plan_expires_at"] and row["plan_expires_at"] < now_iso():
                        return self.send_json(403, {"detail": "Sua assinatura venceu. Renove pelo Pix para voltar a acessar o painel."})
                    user_id = row["id"]
                with db() as conn:
                    row = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                return self.send_json(200, {"token": make_token(user_id, email), "user_id": user_id, "email": email,
                                            "is_admin": bool(row and row["is_admin"])})

            if path == "/api/auth/forgot":
                email = str(body.get("email", "")).strip().lower()
                with db() as conn:
                    row = conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
                    if row:
                        conn.execute("UPDATE users SET reset_requested_at=? WHERE id=?", (now_iso(), row["id"]))
                if row:
                    notify_admins(f"🔑 Pedido de redefinição de senha no IQ.NEXUS Market: {email}. Gere o link na aba Administração e envie para a pessoa.")
                return self.send_json(200, {"message": "Pedido registrado. O administrador vai gerar um link de redefinição e enviar para você."})
            if path == "/api/auth/reset":
                token_value = str(body.get("token", ""))
                new_password = str(body.get("password", ""))
                if len(new_password) < 8:
                    return self.send_json(400, {"detail": "A nova senha precisa de pelo menos 8 caracteres."})
                token_hash = hashlib.sha256(token_value.encode()).hexdigest()
                with db() as conn:
                    row = conn.execute("SELECT * FROM password_resets WHERE token_hash=? AND used=0", (token_hash,)).fetchone()
                    if not row or row["expires_at"] < now_iso():
                        return self.send_json(400, {"detail": "Link inválido ou expirado. Peça um novo ao administrador."})
                    salt = os.urandom(32)
                    conn.execute("UPDATE users SET password_hash=?, salt=?, reset_requested_at=NULL WHERE id=?",
                                 (hash_password(new_password, salt), salt.hex(), row["user_id"]))
                    conn.execute("UPDATE password_resets SET used=1 WHERE id=?", (row["id"],))
                return self.send_json(200, {"message": "Senha redefinida. Entre com a nova senha."})

            user = self.require_user()
            if not user: return
            user_id = user["user_id"]
            if path == "/api/admin/promote":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                    if not me or not me["is_admin"]:
                        return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                    target = int(body.get("user_id", 0))
                    make_admin = 1 if body.get("is_admin", True) else 0
                    if target == user_id and not make_admin:
                        return self.send_json(400, {"detail": "Você não pode remover o próprio acesso de ADM."})
                    if not make_admin:
                        admins = conn.execute("SELECT COUNT(*) AS n FROM users WHERE is_admin=1").fetchone()["n"]
                        target_row = conn.execute("SELECT is_admin FROM users WHERE id=?", (target,)).fetchone()
                        if target_row and target_row["is_admin"] and admins <= 1:
                            return self.send_json(400, {"detail": "Não é possível remover o último ADM do painel."})
                    cursor = conn.execute("UPDATE users SET is_admin=? WHERE id=?", (make_admin, target))
                    if cursor.rowcount == 0:
                        return self.send_json(404, {"detail": "Usuário não encontrado."})
                return self.send_json(200, {"message": "Permissão atualizada."})
            if path == "/api/admin/status":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                    if not me or not me["is_admin"]:
                        return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                    target = int(body.get("user_id", 0))
                    new_status = str(body.get("status", ""))
                    if new_status not in ("approved", "rejected"):
                        return self.send_json(400, {"detail": "Status inválido."})
                    if target == user_id:
                        return self.send_json(400, {"detail": "Você não pode alterar o próprio acesso."})
                    cursor = conn.execute("UPDATE users SET status=? WHERE id=?", (new_status, target))
                    if cursor.rowcount == 0:
                        return self.send_json(404, {"detail": "Usuário não encontrado."})
                return self.send_json(200, {"message": "Acesso autorizado." if new_status == "approved" else "Cadastro recusado."})
            if path == "/api/admin/reset-link":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                    if not me or not me["is_admin"]:
                        return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                    target = int(body.get("user_id", 0))
                    exists = conn.execute("SELECT id FROM users WHERE id=?", (target,)).fetchone()
                    if not exists:
                        return self.send_json(404, {"detail": "Usuário não encontrado."})
                    token_value = secrets.token_urlsafe(32)
                    from datetime import timedelta
                    expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
                    conn.execute("INSERT INTO password_resets(user_id,token_hash,expires_at) VALUES(?,?,?)",
                                 (target, hashlib.sha256(token_value.encode()).hexdigest(), expires))
                return self.send_json(200, {"reset_path": f"/?reset={token_value}", "message": "Link gerado. Ele vale por 1 hora e só pode ser usado uma vez."})
            if path == "/api/admin/plan":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                    if not me or not me["is_admin"]:
                        return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                    target = int(body.get("user_id", 0))
                    plan = str(body.get("plan", ""))
                    if plan not in PLANS:
                        return self.send_json(400, {"detail": "Plano inválido."})
                    cursor = conn.execute("UPDATE users SET plan=? WHERE id=?", (plan, target))
                    if cursor.rowcount == 0:
                        return self.send_json(404, {"detail": "Usuário não encontrado."})
                return self.send_json(200, {"message": f"Plano atualizado para {plan.capitalize()}."})
            if path == "/api/admin/backup/send":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                if not me or not me["is_admin"]:
                    return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                content, counts = make_backup()
                today = datetime.now(timezone.utc).date().isoformat()
                send_telegram_document(get_config(user_id), f"iq-nexus-backup-{today}.json", content,
                                       f"💾 Backup manual do IQ.NEXUS Market · Usuários: {counts['users']} · Sinais: {counts['paper_operations']}")
                return self.send_json(200, {"message": "Backup enviado para o seu Telegram."})
            if path == "/api/admin/renew":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                    if not me or not me["is_admin"]:
                        return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                    target = int(body.get("user_id", 0))
                    days = max(1, min(366, int(body.get("days", 30))))
                    row = conn.execute("SELECT plan_expires_at FROM users WHERE id=?", (target,)).fetchone()
                    if not row:
                        return self.send_json(404, {"detail": "Usuário não encontrado."})
                    from datetime import timedelta
                    base = datetime.now(timezone.utc)
                    if row["plan_expires_at"]:
                        current = datetime.fromisoformat(row["plan_expires_at"])
                        if current > base:
                            base = current
                    expires = (base + timedelta(days=days)).isoformat()
                    conn.execute("UPDATE users SET plan_expires_at=?, status='approved', expiry_alerted_on=NULL WHERE id=?",
                                 (expires, target))
                return self.send_json(200, {"message": f"Assinatura renovada por {days} dias, até {expires[:10]}.", "plan_expires_at": expires})
            if path == "/api/admin/announcement":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                if not me or not me["is_admin"]:
                    return self.send_json(403, {"detail": "Apenas o administrador pode publicar avisos."})
                text = str(body.get("announcement", "")).strip()[:300]
                with db() as conn:
                    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('announcement',?)", (text,))
                return self.send_json(200, {"message": "Aviso publicado no painel." if text else "Aviso removido."})
            if path == "/api/admin/settings":
                with db() as conn:
                    me = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
                    if not me or not me["is_admin"]:
                        return self.send_json(403, {"detail": "Acesso restrito ao administrador."})
                    for key in ("pix_key", "pix_name", "channel_admin", "channel_starter", "channel_pro", "invite_starter", "invite_pro"):
                        if key in body:
                            conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, str(body[key]).strip()))
                return self.send_json(200, {"message": "Configurações salvas."})
            if path == "/api/journal":
                asset = str(body.get("asset", "")).upper()
                direction = str(body.get("direction", ""))
                result = str(body.get("result", ""))
                try:
                    amount = float(body.get("amount", 0))
                    profit = float(body.get("profit", 0))
                except Exception:
                    amount, profit = 0, 0
                if asset not in supported_assets() or direction not in ("COMPRA", "VENDA") \
                        or result not in ("win", "loss", "draw") or amount <= 0:
                    return self.send_json(400, {"detail": "Confira ativo, direção, valor e resultado da operação."})
                if result == "loss" and profit > 0:
                    profit = -profit
                if result == "draw":
                    profit = 0
                with db() as conn:
                    cursor = conn.execute(
                        "INSERT INTO journal(user_id,asset,direction,amount,result,profit,created_at) VALUES(?,?,?,?,?,?,?)",
                        (user_id, asset, direction, amount, result, profit, now_iso()))
                    entry_id = cursor.lastrowid
                return self.send_json(201, {"message": "Operação registrada no diário.", "id": entry_id})
            if path == "/api/journal/delete":
                with db() as conn:
                    conn.execute("DELETE FROM journal WHERE id=? AND user_id=?",
                                 (int(body.get("id", 0)), user_id))
                return self.send_json(200, {"message": "Registro removido."})
            if path == "/api/alerts":
                asset = str(body.get("asset", "")).upper()
                condition = str(body.get("condition", ""))
                try:
                    price = float(body.get("price", 0))
                except Exception:
                    price = 0
                if asset not in supported_assets() or condition not in ("above", "below") or price <= 0:
                    return self.send_json(400, {"detail": "Escolha um ativo válido, condição e preço maior que zero."})
                with db() as conn:
                    cursor = conn.execute(
                        "INSERT INTO price_alerts(user_id,asset,condition,price,created_at) VALUES(?,?,?,?,?)",
                        (user_id, asset, condition, price, now_iso()))
                    alert_id = cursor.lastrowid
                return self.send_json(201, {"message": "Alerta criado. Você recebe no Telegram quando o preço tocar o nível.",
                                            "id": alert_id})
            if path == "/api/alerts/delete":
                with db() as conn:
                    conn.execute("DELETE FROM price_alerts WHERE id=? AND user_id=?",
                                 (int(body.get("id", 0)), user_id))
                return self.send_json(200, {"message": "Alerta removido."})
            if path == "/api/config":
                if not is_admin(user_id):
                    return self.send_json(403, {"detail": "O monitor é administrado pela equipe IQ.NEXUS. Os sinais chegam no canal do seu plano."})
                current = get_config(user_id)
                if not body.get("telegram_token"):
                    body["telegram_token"] = current.get("telegram_token", "")
                body.setdefault("monitor_enabled", current.get("monitor_enabled", False))
                return self.send_json(200, public_config(save_config(user_id, body)))
            if path == "/api/monitor/start":
                if not is_admin(user_id):
                    return self.send_json(403, {"detail": "O monitor é administrado pela equipe IQ.NEXUS."})
                config = get_config(user_id); config["monitor_enabled"] = True; save_config(user_id, config)
                if _running.get(user_id):
                    return self.send_json(200, {"message": "Monitor já está rodando."})
                start_worker(user_id)
                return self.send_json(200, {"message": "Monitor iniciado. Ele religa sozinho se o servidor reiniciar."})
            if path == "/api/monitor/stop":
                if not is_admin(user_id):
                    return self.send_json(403, {"detail": "O monitor é administrado pela equipe IQ.NEXUS."})
                config = get_config(user_id); config["monitor_enabled"] = False; save_config(user_id, config)
                _running[user_id] = False
                return self.send_json(200, {"message": "Monitor parado."})
            if path == "/api/telegram/test":
                if not is_admin(user_id):
                    return self.send_json(403, {"detail": "O monitor é administrado pela equipe IQ.NEXUS."})
                config = get_config(user_id)
                if not config.get("telegram_token") or not config.get("telegram_chat_id"):
                    return self.send_json(400, {"detail": "Configure token e chat ID do Telegram primeiro."})
                sent = []
                for key, label in (("channel_admin", "ADM"), ("channel_starter", "Starter"), ("channel_pro", "Pro")):
                    try:
                        if send_to_channel(config, key, f"✅ IQ.NEXUS: teste do canal {label} recebido com sucesso."):
                            sent.append(label)
                    except Exception:
                        pass
                if not sent:
                    send_telegram(config, "IQ.NEXUS Market: teste de alerta recebido com sucesso.")
                    sent = ["Telegram pessoal"]
                return self.send_json(200, {"message": "Teste enviado para: " + ", ".join(sent) + "."})
            return self.send_json(404, {"detail": "Rota não encontrada"})
        except Exception as exc:
            print(f"Erro interno: {type(exc).__name__}: {exc}"); return self.send_json(500, {"detail": "Erro interno. Tente novamente em instantes."})


def start_worker(user_id: int) -> None:
    if _running.get(user_id):
        return
    thread = threading.Thread(target=worker, args=(user_id,), daemon=True)
    _workers[user_id] = thread
    thread.start()


def resume_monitors() -> None:
    """Religa os monitores que estavam ligados antes de um reinício/deploy."""
    try:
        with db() as conn:
            rows = conn.execute("SELECT user_id, config_json FROM user_config").fetchall()
        for row in rows:
            try:
                if json.loads(row["config_json"]).get("monitor_enabled"):
                    start_worker(row["user_id"])
                    print(f"Monitor do usuário {row['user_id']} religado automaticamente")
            except Exception:
                continue
    except Exception as exc:
        print(f"Não foi possível retomar monitores: {exc}")


_calendar_cache = {"at": 0.0, "events": []}


def economic_calendar() -> list[dict]:
    if time.time() - _calendar_cache["at"] < 1800 and _calendar_cache["events"]:
        return _calendar_cache["events"]
    try:
        req = urllib.request.Request("https://nfs.faireconomy.media/ff_calendar_thisweek.json",
                                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = json.loads(resp.read().decode())
    except Exception:
        return _calendar_cache["events"]
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    events = []
    for e in raw:
        if e.get("impact") not in ("High", "Medium"):
            continue
        try:
            when = datetime.fromisoformat(e["date"]).astimezone(timezone.utc)
        except Exception:
            continue
        if when < now - timedelta(hours=2) or when > now + timedelta(hours=36):
            continue
        local = when - timedelta(hours=3)
        events.append({"title": e.get("title", ""), "country": e.get("country", ""),
                       "impact": e.get("impact", ""), "when": local.strftime("%d/%m %H:%M"),
                       "forecast": e.get("forecast", ""), "previous": e.get("previous", "")})
    events.sort(key=lambda x: x["when"])
    _calendar_cache.update({"at": time.time(), "events": events})
    return events


def check_price_alerts() -> None:
    with db() as conn:
        alerts = conn.execute("SELECT * FROM price_alerts WHERE triggered_at IS NULL").fetchall()
    for alert in alerts:
        try:
            candles = fetch_candles(alert["asset"], "5m")
            price = candles[-1]["close"]
        except Exception:
            continue
        hit = price >= alert["price"] if alert["condition"] == "above" else price <= alert["price"]
        if not hit:
            continue
        with db() as conn:
            conn.execute("UPDATE price_alerts SET triggered_at=? WHERE id=?", (now_iso(), alert["id"]))
        direction = "acima de" if alert["condition"] == "above" else "abaixo de"
        message = (f"🔔 IQ.NEXUS — ALERTA DE PREÇO\n{alert['asset']} está {direction} "
                   f"{alert['price']:.5f} (agora: {price:.5f}).")
        try:
            send_telegram(get_config(alert["user_id"]), message)
        except Exception:
            pass
        add_log(alert["user_id"], message.replace("\n", " | "))


def weekly_report() -> None:
    """Domingo à noite (Fortaleza), envia o resumo da semana ao Telegram de cada usuário aprovado."""
    fortaleza = timezone(timedelta(hours=-3))
    now = datetime.now(fortaleza)
    if now.weekday() != 6 or now.hour < 20:
        return
    week_key = now.strftime("%G-W%V")
    if get_setting("last_weekly_report") == week_key:
        return
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    with db() as conn:
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('last_weekly_report',?)", (week_key,))
        users = conn.execute("SELECT id FROM users WHERE status='approved'").fetchall()
    for user in users:
        uid = user["id"]
        with db() as conn:
            rows = conn.execute(
                """SELECT asset, result, COUNT(*) n FROM paper_operations
                   WHERE user_id=? AND entry_time>=? GROUP BY asset, result""",
                (uid, since)).fetchall()
        wins = sum(r["n"] for r in rows if r["result"] == "win")
        losses = sum(r["n"] for r in rows if r["result"] == "loss")
        draws = sum(r["n"] for r in rows if r["result"] == "draw")
        total = wins + losses + draws
        if not total:
            continue
        accuracy = round(wins / (wins + losses) * 100, 1) if (wins + losses) else 0
        by_asset: dict[str, list[int]] = {}
        for r in rows:
            entry = by_asset.setdefault(r["asset"], [0, 0])
            if r["result"] == "win":
                entry[0] += r["n"]
            elif r["result"] == "loss":
                entry[1] += r["n"]
        ranking = sorted(by_asset.items(),
                           key=lambda kv: (kv[1][0] / sum(kv[1]) if sum(kv[1]) else 0), reverse=True)
        lines = [f"📊 IQ.NEXUS — Resumo da semana",
                 f"Sinais: {total} · ✅ {wins} acertos · ❌ {losses} erros · ➖ {draws} empates",
                 f"Assertividade: {accuracy}%", ""]
        for asset, (w, l) in ranking:
            pct = round(w / (w + l) * 100, 1) if (w + l) else 0
            lines.append(f"• {asset}: {pct}% ({w}/{l})")
        lines += ["", "Sinais por indicadores técnicos, sem garantia de resultado. Opere com gestão de banca."]
        try:
            config = get_config(uid)
            if not send_to_channel(config, "channel_admin", "\n".join(lines)):
                send_telegram(config, "\n".join(lines))
        except Exception as exc:
            print(f"Relatório semanal não enviado ao usuário {uid}: {exc}")


def record_security_event(kind: str, email: str = "", ip: str = "") -> None:
    """Registra evento de seguranca e alerta o ADM em padroes suspeitos."""
    try:
        with db() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS security_events ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, email TEXT, ip TEXT, created_at TEXT)")
            conn.execute("INSERT INTO security_events(kind,email,ip,created_at) VALUES(?,?,?,?)",
                         (kind, email, ip, now_iso()))
            since = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
            recent = conn.execute(
                "SELECT COUNT(*) AS n FROM security_events WHERE kind=? AND created_at>=?",
                (kind, since)).fetchone()["n"]
        if kind == "login_failed" and recent == 10:
            notify_admins(f"🚨 IQ.NEXUS: 10 senhas erradas em 10 minutos (ultimo: {email}, IP {ip}). "
                          "Pode ser ataque de forca bruta; o bloqueio automatico ja esta atuando.")
        elif kind == "register" and recent == 5:
            notify_admins("🚨 IQ.NEXUS: 5 cadastros em 10 minutos. Pode ser cadastro em massa; "
                          "confira a fila na aba Administracao antes de autorizar.")
        elif kind == "admin_denied" and recent == 5:
            notify_admins(f"🚨 IQ.NEXUS: 5 acessos negados a rotas de ADM em 10 minutos (IP {ip}).")
    except Exception as exc:
        print(f"Evento de seguranca: {exc}")


_security_summary_sent_on = ""


def daily_security_summary() -> None:
    """Uma vez por dia, resumo de seguranca no Telegram dos ADMs."""
    global _security_summary_sent_on
    today = datetime.now(timezone(timedelta(hours=-3))).date().isoformat()
    if _security_summary_sent_on == today or get_setting("last_security_summary") == today:
        _security_summary_sent_on = today
        return
    _security_summary_sent_on = today
    since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    with db() as conn:
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('last_security_summary',?)", (today,))
        try:
            rows = conn.execute(
                "SELECT kind, COUNT(*) AS n FROM security_events WHERE created_at>=? GROUP BY kind",
                (since,)).fetchall()
        except Exception:
            rows = []
    counts = {r["kind"]: r["n"] for r in rows}
    notify_admins(
        "🛡️ IQ.NEXUS — Resumo de seguranca (24h)\n"
        f"Logins de ADM: {counts.get('admin_login', 0)} · "
        f"Senhas erradas: {counts.get('login_failed', 0)} · "
        f"Cadastros novos: {counts.get('register', 0)} · "
        f"Acessos negados a ADM: {counts.get('admin_denied', 0)}")


def watchdog() -> None:
    """Vigia monitores ligados: se um parar ou travar, avisa e religa."""
    while True:
        time.sleep(60)
        try:
            check_price_alerts()
        except Exception as exc:
            print(f"Alertas de preço: {exc}")
        try:
            daily_backup()
        except Exception as exc:
            print(f"Backup diário: {exc}")
        try:
            weekly_report()
        except Exception as exc:
            print(f"Relatório semanal: {exc}")
        try:
            daily_security_summary()
        except Exception as exc:
            print(f"Resumo de seguranca: {exc}")
        try:
            with db() as conn:
                rows = conn.execute("SELECT user_id, config_json FROM user_config").fetchall()
            for row in rows:
                try:
                    config = json.loads(row["config_json"])
                except Exception:
                    continue
                if not config.get("monitor_enabled"):
                    continue
                uid = row["user_id"]
                interval = max(30, int(config.get("interval_seconds", 60)))
                stale = time.time() - _last_cycle.get(uid, 0) > interval * 3 + 120
                if not _running.get(uid) or stale:
                    if uid not in _alerted_stale:
                        _alerted_stale.add(uid)
                        alert = "🚨 IQ.NEXUS: o monitor de sinais estava parado/travado e foi religado automaticamente."
                        try:
                            send_telegram(get_config(uid), alert)
                        except Exception:
                            pass
                        notify_admins(alert + f" (usuário {uid})")
                    _running[uid] = False
                    start_worker(uid)
                else:
                    _alerted_stale.discard(uid)
            with db() as conn:
                soon = conn.execute("""SELECT id,email,plan,plan_expires_at,expiry_alerted_on FROM users
                    WHERE is_admin=0 AND plan_expires_at IS NOT NULL""").fetchall()
            today = datetime.now(timezone.utc).date().isoformat()
            for u in soon:
                days_left = (datetime.fromisoformat(u["plan_expires_at"]).date() - datetime.now(timezone.utc).date()).days
                if days_left <= 3 and u["expiry_alerted_on"] != today:
                    with db() as conn:
                        conn.execute("UPDATE users SET expiry_alerted_on=? WHERE id=?", (today, u["id"]))
                    if days_left < 0:
                        notify_admins(f"🚨 Assinatura vencida: {u['email']} (plano {u['plan'].capitalize()}). Acesso ao painel pausado. Remova o cliente do canal {u['plan'].capitalize()} no Telegram até renovar.")
                    else:
                        notify_admins(f"⏰ Assinatura de {u['email']} (plano {u['plan'].capitalize()}) vence em {days_left} dia(s), em {u['plan_expires_at'][:10]}.")
        except Exception as exc:
            print(f"Watchdog: {exc}")


def main() -> None:
    init_db()
    try:
        with db() as conn:
            conn.execute("UPDATE paper_operations SET result='draw' WHERE result IN ('win','loss') AND change_percent IS NOT NULL AND ABS(change_percent) < 0.0005")
    except Exception:
        pass
    resume_monitors()
    threading.Thread(target=watchdog, daemon=True).start()
    port = int(os.environ.get("PORT", "8000"))
    print(f"IQ.NEXUS Market em http://0.0.0.0:{port} (sinais para operação manual)")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
