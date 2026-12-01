"""Tiny database adapter so the same app code runs on MySQL and SQLite.

Write SQL with %s placeholders. Rows always come back as plain dicts with
dates as 'YYYY-MM-DD' strings, datetimes as 'YYYY-MM-DD HH:MM:SS' strings
and decimals as floats, whichever backend is used.
"""
import re
import sqlite3
from datetime import date, datetime
from decimal import Decimal

from flask import g

import config

IS_MYSQL = config.DB_BACKEND == "mysql"


class AppError(Exception):
    """A user-facing error (bad input, business-rule violation...)."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _clean_value(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.isoformat()
    return v


def _clean_rows(rows):
    return [{k: _clean_value(v) for k, v in dict(r).items()} for r in rows]


def friendly_error(exc):
    """Turn a driver / stored-procedure / trigger error into a readable message."""
    text = str(exc.args[1]) if len(exc.args) > 1 and isinstance(exc.args[0], int) else str(exc)
    low = text.lower()
    if "duplicate entry" in low or "unique constraint failed" in low:
        m = re.search(r"for key '(?:[\w]+\.)?(\w+)'", text) or re.search(r"UNIQUE constraint failed: \w+\.(\w+)", text)
        field = (m.group(1) if m else "value").replace("_", " ")
        return f"That {field} is already registered."
    if "check constraint" in low or "constraint failed" in low:
        return "A value is outside the allowed range."
    if "foreign key" in low:
        return "This record is linked to other records and cannot be changed that way."
    return text


class Database:
    def __init__(self, raw):
        self.raw = raw

    # ---- low level -----------------------------------------------------
    def _sql(self, sql):
        return sql if IS_MYSQL else sql.replace("%s", "?")

    def _cursor(self):
        return self.raw.cursor()

    def query(self, sql, params=()):
        cur = self._cursor()
        try:
            cur.execute(self._sql(sql), tuple(params))
            rows = cur.fetchall() if cur.description else []
            if IS_MYSQL:
                while cur.nextset():
                    pass
            return _clean_rows(rows)
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AppError(friendly_error(exc)) from exc
        finally:
            cur.close()

    def one(self, sql, params=()):
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql, params=()):
        """Run INSERT/UPDATE/DELETE. Returns (rowcount, lastrowid)."""
        cur = self._cursor()
        try:
            cur.execute(self._sql(sql), tuple(params))
            return cur.rowcount, cur.lastrowid
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AppError(friendly_error(exc)) from exc
        finally:
            cur.close()

    def call(self, name, args=()):
        """Call a MySQL stored procedure and return its first result set."""
        assert IS_MYSQL, "stored procedures exist only on MySQL"
        marks = ", ".join(["%s"] * len(args))
        return self.query(f"CALL {name}({marks})", args)

    # ---- transactions (used by the SQLite code path) ---------------------
    def begin(self):
        self.raw.cursor().execute("BEGIN IMMEDIATE" if not IS_MYSQL else "START TRANSACTION")

    def commit(self):
        self.raw.cursor().execute("COMMIT")

    def rollback(self):
        try:
            self.raw.cursor().execute("ROLLBACK")
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        try:
            self.raw.close()
        except Exception:  # noqa: BLE001
            pass


def open_raw(database=True):
    if IS_MYSQL:
        import pymysql
        import pymysql.cursors

        return pymysql.connect(
            host=config.MYSQL_HOST,
            port=config.MYSQL_PORT,
            user=config.MYSQL_USER,
            password=config.MYSQL_PASSWORD,
            database=config.MYSQL_DATABASE if database else None,
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
        )
    conn = sqlite3.connect(config.SQLITE_PATH, timeout=15, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def get_db():
    if "db" not in g:
        g.db = Database(open_raw())
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def standalone():
    """A Database outside of a Flask request (setup / seeding scripts)."""
    return Database(open_raw())
