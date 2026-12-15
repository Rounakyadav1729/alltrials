import io
import logging
import os
import re
from collections import OrderedDict
from datetime import date
from pathlib import Path

import pandas as pd
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import analytics as an
import auth
import forecasting as fc
from store import MONGODB_URI, DuplicateEmail, store

log = logging.getLogger("stocksense")
SAMPLE = Path(__file__).parent / "sample_data"
MAX_BYTES, MAX_ROWS = 10 * 1024 * 1024, 500_000

store.init()
app = FastAPI(title="StockSense API")
_origins = os.getenv("ALLOWED_ORIGINS", "").strip()
if _origins:
    ORIGINS = [o.strip().rstrip("/") for o in _origins.split(",") if o.strip()]
elif MONGODB_URI:
    ORIGINS = ["*"]  # cloud default: any frontend may call (auth uses a bearer token, not cookies). Set ALLOWED_ORIGINS to restrict.
else:
    ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=["*"], allow_headers=["*"])

# ---------- helpers ----------
CACHE = OrderedDict()         # (user_id, dataset_id) -> (sales, stock) dataframes
REPORT_CACHE = OrderedDict()  # (user_id, dataset_id, limit) -> (items, skipped); a dataset never changes

def _trim(d, n=20):
    while len(d) > n:
        d.popitem(last=False)

def csv_bytes(df):
    return df.to_csv(index=False).encode()

def load(uid, did):
    key = (uid, did)
    if key not in CACHE:
        files = store.load_files(uid, did)
        if not files:
            raise HTTPException(400, "Dataset files are missing. Please upload again.")
        CACHE[key] = (pd.read_csv(io.BytesIO(files[0]), parse_dates=["date"], dtype={"sku": str}),
                      pd.read_csv(io.BytesIO(files[1]), dtype={"sku": str}))
        _trim(CACHE)
    CACHE.move_to_end(key)
    return CACHE[key]

def need_ds(uid):
    ds = store.active_dataset(uid)
    if not ds:
        raise HTTPException(400, "Upload your sales and stock files first.")
    return (ds, *load(uid, ds["id"]))

def need(uid):
    return need_ds(uid)[1:]

def owned(uid, did):
    ds = store.get_dataset(uid, did)  # owner check: only this user's datasets are found
    if not ds:
        raise HTTPException(404, "Dataset not found.")
    return ds

def read_any(raw: bytes, name: str):
    if len(raw) > MAX_BYTES:
        raise HTTPException(413, f"{name} is larger than 10 MB.")
    try:
        if name.lower().endswith((".xlsx", ".xls")):
            return pd.read_excel(io.BytesIO(raw))
        return pd.read_csv(io.BytesIO(raw))
    except Exception:
        raise HTTPException(400, f"Could not read {name}. Upload a valid CSV or Excel file.")

def create_dataset(uid, name, sales_df, stock_df):
    try:
        sales, stock = an.clean_sales(sales_df), an.clean_stock(stock_df)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if len(sales) > MAX_ROWS:
        raise HTTPException(400, f"Too many rows (limit {MAX_ROWS:,}).")
    meta = {"name": name, "rows": len(sales), "skus": int(sales.sku.nunique()),
            "date_from": str(sales.date.min().date()), "date_to": str(sales.date.max().date())}
    try:
        did = store.create_dataset(uid, meta, csv_bytes(sales), csv_bytes(stock))
    except ValueError as e:
        raise HTTPException(400, str(e))
    CACHE[(uid, did)] = (sales, stock)
    _trim(CACHE)
    return {"id": did, "rows": len(sales), "skus": meta["skus"], "missing_in_stock": sorted(set(sales.sku) - set(stock.sku))}

def seed_demo():
    """Optional: DEMO_EMAIL + DEMO_PASSWORD create a ready demo account with sample data at startup."""
    email, pw = os.getenv("DEMO_EMAIL", "").strip().lower(), os.getenv("DEMO_PASSWORD", "")
    if not email or not pw:
        return
    if not 8 <= len(pw) <= 72:
        log.warning("DEMO_PASSWORD must be 8 to 72 characters; demo account skipped.")
        return
    try:
        u = store.get_user_by_email(email) or store.create_user(email, "Demo", auth.hash_pw(pw))
        if not store.list_datasets(u["id"]):
            create_dataset(u["id"], "Sample data", pd.read_csv(SAMPLE / "sales.csv"), pd.read_csv(SAMPLE / "stock.csv"))
    except Exception:
        log.exception("Demo seed failed")

seed_demo()

# ---------- health ----------
@app.get("/api/health")
def health():
    try:
        store.ping()
        return {"ok": True, "storage": store.name}
    except Exception:
        raise HTTPException(503, "Storage is not reachable.")

# ---------- auth ----------
class Cred(BaseModel):
    email: str
    password: str
    name: str = ""

@app.post("/api/auth/register")
def register(c: Cred):
    email = c.email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(400, "Enter a valid email address.")
    if not 8 <= len(c.password) <= 72:
        raise HTTPException(400, "Password must be 8 to 72 characters.")
    try:
        u = store.create_user(email, c.name.strip(), auth.hash_pw(c.password))
    except DuplicateEmail:
        raise HTTPException(409, "This email is already registered.")
    return {"token": auth.make_token(u["id"]), "user": u}

@app.post("/api/auth/login")
def login(c: Cred):
    u = store.get_user_by_email(c.email.strip().lower())
    if not u or not auth.check_pw(c.password, u["password_hash"]):
        raise HTTPException(400, "Wrong email or password.")
    return {"token": auth.make_token(u["id"]), "user": {"id": u["id"], "email": u["email"], "name": u["name"]}}

@app.get("/api/auth/me")
def me(u=Depends(auth.current_user)):
    return u

# ---------- datasets ----------
@app.get("/api/status")
def status(u=Depends(auth.current_user)):
    return {"loaded": store.active_dataset(u["id"]) is not None}

@app.get("/api/datasets")
def datasets(u=Depends(auth.current_user)):
    return store.list_datasets(u["id"])

@app.post("/api/datasets/upload")
async def upload(name: str = Form(""), sales_file: UploadFile = File(...), stock_file: UploadFile = File(...),
                 u=Depends(auth.current_user)):
    sales = read_any(await sales_file.read(), sales_file.filename)
    stock = read_any(await stock_file.read(), stock_file.filename)
    return create_dataset(u["id"], name.strip() or f"Upload {date.today()}", sales, stock)

@app.post("/api/datasets/sample")
def sample(u=Depends(auth.current_user)):
    return create_dataset(u["id"], "Sample data", pd.read_csv(SAMPLE / "sales.csv"), pd.read_csv(SAMPLE / "stock.csv"))

@app.post("/api/datasets/{did}/activate")
def activate(did: str, u=Depends(auth.current_user)):
    owned(u["id"], did)
    store.activate(u["id"], did)
    return {"ok": True}

@app.delete("/api/datasets/{did}")
def delete(did: str, u=Depends(auth.current_user)):
    owned(u["id"], did)
    store.delete_dataset(u["id"], did)
    for c in (CACHE, REPORT_CACHE):
        for k in [k for k in c if k[:2] == (u["id"], did)]:
            c.pop(k)
    return {"ok": True}

# ---------- analytics ----------
@app.get("/api/products")
def products(u=Depends(auth.current_user)):
    return [{"sku": k, "product": v} for k, v in an.names(need(u["id"])[0]).items()]

@app.get("/api/analytics/summary")
def summary(u=Depends(auth.current_user)):
    s, st = need(u["id"])
    return an.summary(s, st)

@app.get("/api/analytics/monthly")
def monthly(sku: str = "ALL", u=Depends(auth.current_user)):
    return an.monthly(need(u["id"])[0], sku)

@app.get("/api/analytics/top-products")
def top_products(n: int = 10, u=Depends(auth.current_user)):
    return an.top_products(need(u["id"])[0], min(n, 50))

@app.get("/api/analytics/inventory")
def inventory(u=Depends(auth.current_user)):
    s, st = need(u["id"])
    return an.inventory(s, st)

# ---------- forecast and report ----------
class ForecastReq(BaseModel):
    sku: str = "ALL"
    horizon: str = "month"  # "week" or "month"

@app.post("/api/forecast")
def forecast(req: ForecastReq, u=Depends(auth.current_user)):
    s, st = need(u["id"])
    try:
        return fc.forecast(s, st, req.sku, 7 if req.horizon == "week" else 30)
    except ValueError as e:
        raise HTTPException(400, str(e))

def report_items(s, st, limit=50):
    inv = {i["sku"]: i for i in an.inventory(s, st)}
    owners = dict(zip(st.sku, st.owner_email.fillna(""))) if "owner_email" in st else {}
    items, skipped = [], []
    for t in an.top_products(s, limit):  # best sellers first keeps it fast
        try:
            r = fc.forecast(s, st, t["sku"], 30)
        except ValueError:
            skipped.append(t["sku"])
            continue
        stk = r["stock"] or {}
        items.append({"sku": t["sku"], "product": t["product"], "forecast_30d": r["total"], "model": r["model"],
                      "wape": r["wape"], "current_stock": stk.get("current"), "days_left": stk.get("days_left"),
                      "lead_time_days": stk.get("lead_time_days"), "reorder_point": stk.get("reorder_point"),
                      "order_qty": stk.get("order_qty", 0), "status": stk.get("status", "No stock data"),
                      "stock_health": inv.get(t["sku"], {}).get("status"), "owner_email": owners.get(t["sku"], "")})
    rank = {"Urgent": 0, "Reorder soon": 1, "Overstock": 2, "OK": 3}
    items.sort(key=lambda x: rank.get(x["status"], 4))
    return items, skipped

def cached_items(uid, ds, s, st, limit):
    key = (uid, ds["id"], limit)  # slow part: computed once per dataset, then reused
    if key not in REPORT_CACHE:
        REPORT_CACHE[key] = report_items(s, st, limit)
        _trim(REPORT_CACHE)
    return REPORT_CACHE[key]

@app.get("/api/report")
def report(u=Depends(auth.current_user)):
    ds, s, st = need_ds(u["id"])
    items, skipped = cached_items(u["id"], ds, s, st, 50)
    return {"summary": an.summary(s, st), "items": items, "skipped": skipped,
            "total_order_qty": sum(i["order_qty"] for i in items),
            "urgent_count": sum(1 for i in items if i["status"] == "Urgent")}

@app.get("/api/automation/reorders")
def automation_reorders(statuses: str = "Urgent,Reorder soon", u=Depends(auth.current_user)):
    """For n8n: products to reorder, grouped by the responsible person's email."""
    ds, s, st = need_ds(u["id"])
    want = {x.strip() for x in statuses.split(",")}
    items, _ = cached_items(u["id"], ds, s, st, 200)
    todo = [i for i in items if i["status"] in want and i["order_qty"] > 0]
    groups, no_owner = {}, []
    for i in todo:
        (groups.setdefault(i["owner_email"], []) if i["owner_email"] else no_owner).append(i)
    return {"date": str(date.today()), "data_until": str(s.date.max().date()), "total_items": len(todo),
            "groups": [{"owner_email": k, "items": v} for k, v in groups.items()], "no_owner": no_owner}
