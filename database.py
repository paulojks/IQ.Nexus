"""
Database - SQLite com SQLAlchemy
Mesma lógica do original, adaptada para FastAPI
"""

import sqlite3
import os
import json
import logging
from datetime import datetime, timedelta
from hashlib import pbkdf2_hmac

DB_PATH = os.environ.get("DB_PATH", "database.db")
PASSWORD_ITERATIONS = 100_000


class Database:

    @staticmethod
    def init_db():
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_config (
            user_id INTEGER PRIMARY KEY,
            telegram_token TEXT,
            telegram_chat_id TEXT,
            broker_email TEXT,
            broker_password TEXT,
            strategy_settings TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            asset TEXT NOT NULL,
            direction TEXT NOT NULL,
            amount REAL,
            entry_time TEXT NOT NULL,
            expiration_time TEXT NOT NULL,
            result TEXT,
            profit REAL,
            source TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        """)
        conn.commit()
        conn.close()
        logging.info("DB inicializado.")

    @staticmethod
    def create_user(email: str, password: str):
        salt = os.urandom(32)
        pw_hash = pbkdf2_hmac("sha256", password.encode(), salt, PASSWORD_ITERATIONS).hex()
        try:
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute(
                "INSERT INTO users (email, password_hash, salt, created_at) VALUES (?,?,?,?)",
                (email, pw_hash, salt.hex(), datetime.now().isoformat())
            )
            conn.commit()
            return c.lastrowid
        except sqlite3.IntegrityError:
            return None
        finally:
            conn.close()

    @staticmethod
    def authenticate_user(email: str, password: str):
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT id, password_hash, salt FROM users WHERE email=?", (email,))
        row = c.fetchone()
        conn.close()
        if not row:
            return None
        user_id, stored_hash, salt_hex = row
        salt = bytes.fromhex(salt_hex)
        pw_hash = pbkdf2_hmac("sha256", password.encode(), salt, PASSWORD_ITERATIONS).hex()
        return user_id if pw_hash == stored_hash else None

    @staticmethod
    def save_config(user_id: int, config: dict):
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
            INSERT OR REPLACE INTO user_config
            (user_id, telegram_token, telegram_chat_id, broker_email, broker_password, strategy_settings)
            VALUES (?,?,?,?,?,?)
        """, (
            user_id,
            config["telegram"]["token"],
            config["telegram"]["chat_id"],
            config["broker"]["email"],
            config["broker"]["password"],
            json.dumps(config["strategy"])
        ))
        conn.commit()
        conn.close()
        return True

    @staticmethod
    def get_config(user_id: int):
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
            SELECT telegram_token, telegram_chat_id, broker_email, broker_password, strategy_settings
            FROM user_config WHERE user_id=?
        """, (user_id,))
        row = c.fetchone()
        conn.close()
        if not row:
            return None
        return {
            "telegram": {"token": row[0] or "", "chat_id": row[1] or ""},
            "broker": {"email": row[2] or "", "password": row[3] or ""},
            "strategy": json.loads(row[4]) if row[4] else {}
        }

    @staticmethod
    def save_operation(user_id: int, asset: str, direction: str, amount: float,
                       duration_minutes: int, source: str):
        entry = datetime.now()
        expiry = entry + timedelta(minutes=duration_minutes)
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
            INSERT INTO operations (user_id,asset,direction,amount,entry_time,expiration_time,source)
            VALUES (?,?,?,?,?,?,?)
        """, (user_id, asset, direction, amount, entry.isoformat(), expiry.isoformat(), source))
        conn.commit()
        op_id = c.lastrowid
        conn.close()
        return op_id

    @staticmethod
    def update_operation(op_id: int, result: str, profit: float = None):
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("UPDATE operations SET result=?, profit=? WHERE id=?", (result, profit, op_id))
        conn.commit()
        conn.close()

    @staticmethod
    def get_operations(user_id: int, limit: int = 50):
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
            SELECT id,asset,direction,amount,entry_time,expiration_time,result,profit,source
            FROM operations WHERE user_id=?
            ORDER BY entry_time DESC LIMIT ?
        """, (user_id, limit))
        rows = c.fetchall()
        conn.close()
        return [
            {
                "id": r[0], "asset": r[1], "direction": r[2], "amount": r[3],
                "entry_time": r[4], "expiration_time": r[5],
                "result": r[6], "profit": r[7], "source": r[8]
            }
            for r in rows
        ]

    @staticmethod
    def get_stats(user_id: int):
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("""
            SELECT
                COUNT(*) as total,
                SUM(CASE WHEN result='win' THEN 1 ELSE 0 END) as wins,
                SUM(CASE WHEN result='loss' THEN 1 ELSE 0 END) as losses,
                SUM(COALESCE(profit,0)) as total_profit
            FROM operations WHERE user_id=? AND result IS NOT NULL
        """, (user_id,))
        row = c.fetchone()
        conn.close()
        total, wins, losses, profit = row
        return {
            "total": total or 0,
            "wins": wins or 0,
            "losses": losses or 0,
            "winrate": round((wins / total * 100) if total else 0, 1),
            "total_profit": round(profit or 0, 2)
        }
