import pandas as pd

def _norm(df):
    df = df.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    return df

def clean_sales(df):
    df = _norm(df)
    missing = {"date", "sku", "qty"} - set(df.columns)
    if missing:
        raise ValueError(f"Sales file is missing columns: {', '.join(sorted(missing))}")
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    bad = int(df["date"].isna().sum())
    if bad:
        raise ValueError(f"{bad} rows have an invalid date. Use the YYYY-MM-DD format.")
    df["qty"] = pd.to_numeric(df["qty"], errors="coerce")
    if df["qty"].isna().any():
        raise ValueError("qty must be a number in every row.")
    if (df["qty"] < 0).any():
        raise ValueError("qty has negative values.")
    df["sku"] = df["sku"].astype(str).str.strip()
    df["product"] = df["product"].astype(str) if "product" in df else df["sku"]
    df["price"] = pd.to_numeric(df["price"], errors="coerce").fillna(0.0) if "price" in df else 0.0
    df["revenue"] = df["qty"] * df["price"]
    return df[["date", "sku", "product", "qty", "price", "revenue"]]

def clean_stock(df):
    df = _norm(df)
    missing = {"sku", "current_stock"} - set(df.columns)
    if missing:
        raise ValueError(f"Stock file is missing columns: {', '.join(sorted(missing))}")
    df["sku"] = df["sku"].astype(str).str.strip()
    df["current_stock"] = pd.to_numeric(df["current_stock"], errors="coerce").fillna(0)
    if "lead_time_days" not in df:
        df["lead_time_days"] = 7
    df["lead_time_days"] = pd.to_numeric(df["lead_time_days"], errors="coerce").fillna(7)
    if "owner_email" in df:
        df["owner_email"] = df["owner_email"].fillna("").astype(str).str.strip().str.lower()
    else:
        df["owner_email"] = ""
    return df[["sku", "current_stock", "lead_time_days", "owner_email"]]

def names(sales):
    return sales.drop_duplicates("sku").set_index("sku")["product"].to_dict()

def monthly(sales, sku=None):
    df = sales if not sku or sku == "ALL" else sales[sales.sku == sku]
    g = df.groupby(df.date.dt.to_period("M")).agg(qty=("qty", "sum"), revenue=("revenue", "sum"))
    return [{"month": str(i), "qty": int(r.qty), "revenue": round(float(r.revenue), 2)} for i, r in g.iterrows()]

def top_products(sales, n=10):
    g = (sales.groupby(["sku", "product"]).agg(qty=("qty", "sum"), revenue=("revenue", "sum"))
         .reset_index().sort_values("qty", ascending=False).head(n))
    return [{"sku": r.sku, "product": r["product"], "qty": int(r.qty), "revenue": round(float(r.revenue), 2)}
            for _, r in g.iterrows()]

def inventory(sales, stock):
    end = sales.date.max()
    nm = names(sales)
    out = []
    for _, r in stock.iterrows():
        s = sales[sales.sku == r.sku]
        last90 = s[s.date > end - pd.Timedelta(days=90)].qty.sum()
        last60 = s[s.date > end - pd.Timedelta(days=60)].qty.sum()
        avg = last90 / 90
        dos = r.current_stock / avg if avg > 0 else None
        if last60 == 0 and r.current_stock > 0:
            status = "Dead stock"
        elif dos is not None and dos > 90:
            status = "Overstock"
        elif dos is not None and dos < r.lead_time_days:
            status = "Low stock"
        else:
            status = "Healthy"
        out.append({"sku": r.sku, "product": nm.get(r.sku, r.sku), "current_stock": int(r.current_stock),
                    "avg_daily_sales": round(float(avg), 1), "days_of_stock": None if dos is None else round(float(dos), 1),
                    "lead_time_days": int(r.lead_time_days), "last_90d_sales": int(last90), "status": status})
    return out

def summary(sales, stock):
    inv = inventory(sales, stock)
    top = top_products(sales, 1)[0]
    mo = max(monthly(sales), key=lambda m: m["qty"])
    count = lambda s: sum(1 for i in inv if i["status"] == s)
    return {"total_qty": int(sales.qty.sum()), "total_revenue": round(float(sales.revenue.sum()), 2),
            "total_skus": int(sales.sku.nunique()), "from": str(sales.date.min().date()), "to": str(sales.date.max().date()),
            "best_product": top, "best_month": mo, "overstock_count": count("Overstock"),
            "dead_count": count("Dead stock"), "low_stock_count": count("Low stock")}
