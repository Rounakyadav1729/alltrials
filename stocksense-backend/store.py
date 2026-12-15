"""Storage layer. Everything that saves data lives here.

MONGODB_URI not set -> SQLite + files in DATA_DIR (local, same layout as before)
MONGODB_URI set     -> MongoDB (Atlas). Nothing is written to disk.
"""
import gzip
import os
import secrets
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")  # local .env file; real environment variables (Render, Vercel) win

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).parent / "data"))
MONGODB_URI = os.getenv("MONGODB_URI", "").strip()
MAX_STORED_BYTES = 15 * 1024 * 1024  # MongoDB document limit is 16 MB

class DuplicateEmail(Exception):
    pass

def _fmt(ds):
    return {"id": str(ds["id"]), "name": ds["name"], "uploaded_at": str(ds["uploaded_at"]), "rows": ds["rows"],
            "skus": ds["skus"], "date_from": ds["date_from"], "date_to": ds["date_to"], "is_active": bool(ds["is_active"])}

# ------------------------------------------------------------------ SQLite
class SqliteStore:
    name = "sqlite"

    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.path = DATA_DIR / "app.db"

    def _run(self, sql, args=(), fetch=None):
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        try:
            cur = c.execute(sql, args)
            c.commit()
            if fetch == "one":
                r = cur.fetchone()
                return dict(r) if r else None
            if fetch == "all":
                return [dict(r) for r in cur.fetchall()]
            return cur.lastrowid
        finally:
            c.close()

    @staticmethod
    def _i(x):
        try:
            return int(x)
        except (TypeError, ValueError):
            return None

    def init(self):
        self._run("""CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL,
            name TEXT, password_hash TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
        self._run("""CREATE TABLE IF NOT EXISTS datasets(id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, name TEXT NOT NULL,
            uploaded_at TEXT DEFAULT CURRENT_TIMESTAMP, rows INTEGER, skus INTEGER, date_from TEXT, date_to TEXT,
            is_active INTEGER DEFAULT 0)""")

    def ping(self):
        self._run("SELECT 1")

    def create_user(self, email, name, password_hash):
        try:
            uid = self._run("INSERT INTO users(email,name,password_hash) VALUES(?,?,?)", (email, name, password_hash))
        except sqlite3.IntegrityError:
            raise DuplicateEmail()
        return {"id": str(uid), "email": email, "name": name}

    def get_user_by_email(self, email):
        u = self._run("SELECT * FROM users WHERE email=?", (email,), "one")
        return u and {**u, "id": str(u["id"])}

    def get_user(self, uid):
        u = self._run("SELECT id,email,name FROM users WHERE id=?", (self._i(uid),), "one")
        return u and {**u, "id": str(u["id"])}

    def list_datasets(self, uid):
        return [_fmt(r) for r in self._run("SELECT * FROM datasets WHERE user_id=? ORDER BY id DESC", (self._i(uid),), "all")]

    def get_dataset(self, uid, did):
        r = self._run("SELECT * FROM datasets WHERE id=? AND user_id=?", (self._i(did), self._i(uid)), "one")
        return r and _fmt(r)

    def active_dataset(self, uid):
        r = self._run("SELECT * FROM datasets WHERE user_id=? AND is_active=1", (self._i(uid),), "one")
        return r and _fmt(r)

    def activate(self, uid, did):
        self._run("UPDATE datasets SET is_active=CASE WHEN id=? THEN 1 ELSE 0 END WHERE user_id=?", (self._i(did), self._i(uid)))

    def _folder(self, uid, did):
        return DATA_DIR / str(uid) / str(did)

    def create_dataset(self, uid, meta, sales_csv, stock_csv):
        did = self._run("INSERT INTO datasets(user_id,name,rows,skus,date_from,date_to) VALUES(?,?,?,?,?,?)",
                        (self._i(uid), meta["name"], meta["rows"], meta["skus"], meta["date_from"], meta["date_to"]))
        d = self._folder(uid, did)
        d.mkdir(parents=True, exist_ok=True)
        (d / "sales.csv").write_bytes(sales_csv)
        (d / "stock.csv").write_bytes(stock_csv)
        self.activate(uid, did)
        return str(did)

    def load_files(self, uid, did):
        d = self._folder(uid, did)
        if not (d / "sales.csv").exists() or not (d / "stock.csv").exists():
            return None
        return (d / "sales.csv").read_bytes(), (d / "stock.csv").read_bytes()

    def delete_dataset(self, uid, did):
        ds = self.get_dataset(uid, did)
        self._run("DELETE FROM datasets WHERE id=?", (self._i(did),))
        shutil.rmtree(self._folder(uid, did), ignore_errors=True)
        if ds and ds["is_active"]:
            last = self._run("SELECT id FROM datasets WHERE user_id=? ORDER BY id DESC LIMIT 1", (self._i(uid),), "one")
            if last:
                self.activate(uid, last["id"])

# ----------------------------------------------------------------- MongoDB
class MongoStore:
    name = "mongodb"

    def __init__(self, uri, client=None):
        if client is None:
            from pymongo import MongoClient
            client = MongoClient(uri, serverSelectionTimeoutMS=8000)
        self.client = client
        self.db = client[os.getenv("MONGODB_DB", "stocksense")]

    @staticmethod
    def _oid(x):
        from bson import ObjectId
        try:
            return ObjectId(str(x))
        except Exception:
            return None

    def init(self):
        self.db.users.create_index("email", unique=True)
        self.db.datasets.create_index("user_id")

    def ping(self):
        self.client.admin.command("ping")

    def get_secret(self):
        """JWT signing key kept in MongoDB (created once, shared by all server instances)."""
        self.db.settings.update_one({"_id": "jwt_secret"}, {"$setOnInsert": {"value": secrets.token_hex(32)}}, upsert=True)
        return self.db.settings.find_one({"_id": "jwt_secret"})["value"]

    def create_user(self, email, name, password_hash):
        if self.db.users.find_one({"email": email}):
            raise DuplicateEmail()
        try:
            r = self.db.users.insert_one({"email": email, "name": name, "password_hash": password_hash,
                                          "created_at": datetime.now(timezone.utc).isoformat()})
        except Exception as e:
            if "Duplicate" in type(e).__name__:
                raise DuplicateEmail()
            raise
        return {"id": str(r.inserted_id), "email": email, "name": name}

    def get_user_by_email(self, email):
        u = self.db.users.find_one({"email": email})
        return u and {"id": str(u["_id"]), "email": u["email"], "name": u.get("name"), "password_hash": u["password_hash"]}

    def get_user(self, uid):
        o = self._oid(uid)
        u = o and self.db.users.find_one({"_id": o})
        return u and {"id": str(u["_id"]), "email": u["email"], "name": u.get("name")}

    @staticmethod
    def _ds(d):
        return _fmt({**d, "id": d["_id"]})

    def list_datasets(self, uid):
        return [self._ds(d) for d in self.db.datasets.find({"user_id": str(uid)}).sort("_id", -1)]

    def get_dataset(self, uid, did):
        o = self._oid(did)
        d = o and self.db.datasets.find_one({"_id": o, "user_id": str(uid)})
        return d and self._ds(d)

    def active_dataset(self, uid):
        d = self.db.datasets.find_one({"user_id": str(uid), "is_active": True})
        return d and self._ds(d)

    def activate(self, uid, did):
        self.db.datasets.update_many({"user_id": str(uid)}, {"$set": {"is_active": False}})
        self.db.datasets.update_one({"_id": self._oid(did), "user_id": str(uid)}, {"$set": {"is_active": True}})

    def create_dataset(self, uid, meta, sales_csv, stock_csv):
        from bson import Binary
        s, t = gzip.compress(sales_csv), gzip.compress(stock_csv)
        if len(s) > MAX_STORED_BYTES or len(t) > MAX_STORED_BYTES:
            raise ValueError("Data is too large to store.")
        r = self.db.datasets.insert_one({"user_id": str(uid), **meta, "uploaded_at": datetime.now(timezone.utc).isoformat(),
                                         "is_active": False})
        self.db.dataset_files.insert_one({"_id": r.inserted_id, "user_id": str(uid), "sales": Binary(s), "stock": Binary(t)})
        self.activate(uid, r.inserted_id)
        return str(r.inserted_id)

    def load_files(self, uid, did):
        o = self._oid(did)
        f = o and self.db.dataset_files.find_one({"_id": o, "user_id": str(uid)})
        return f and (gzip.decompress(bytes(f["sales"])), gzip.decompress(bytes(f["stock"])))

    def delete_dataset(self, uid, did):
        ds, o = self.get_dataset(uid, did), self._oid(did)
        self.db.datasets.delete_one({"_id": o, "user_id": str(uid)})
        self.db.dataset_files.delete_one({"_id": o, "user_id": str(uid)})
        if ds and ds["is_active"]:
            last = self.db.datasets.find_one({"user_id": str(uid)}, sort=[("_id", -1)])
            if last:
                self.activate(uid, last["_id"])

store = MongoStore(MONGODB_URI) if MONGODB_URI else SqliteStore()
