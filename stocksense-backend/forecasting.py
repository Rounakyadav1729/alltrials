import numpy as np, pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing, SimpleExpSmoothing

Z = 1.65  # 95% service level

def series_for(sales, sku):
    df = sales if sku == "ALL" else sales[sales.sku == sku]
    if df.empty:
        raise ValueError(f"No sales found for {sku}.")
    s = df.groupby("date").qty.sum()
    idx = pd.date_range(s.index.min(), sales.date.max())
    return s.reindex(idx, fill_value=0.0).astype(float)

def _ma(tr, h): return np.full(h, tr[-14:].mean())
def _ses(tr, h): return SimpleExpSmoothing(tr, initialization_method="estimated").fit().forecast(h)
def _hw(tr, h):
    return ExponentialSmoothing(tr, seasonal="add", seasonal_periods=7, initialization_method="estimated").fit().forecast(h)

MODELS = {"Moving average": _ma, "Exponential smoothing": _ses, "Holt-Winters": _hw}

def forecast(sales, stock, sku, horizon_days):
    s = series_for(sales, sku)
    y = s.values
    n = len(y)
    if n < 21:
        raise ValueError("Need at least 3 weeks of sales history to forecast.")
    test = min(28, n // 4)
    tr, te = y[:-test], y[-test:]
    res = []
    for name, fn in MODELS.items():
        try:
            if name == "Holt-Winters" and len(tr) < 28:
                continue
            p = np.clip(np.asarray(fn(tr, test)), 0, None)
            res.append({"model": name, "wape": round(float(np.abs(te - p).sum() / max(te.sum(), 1e-9) * 100), 1), "_e": te - p})
        except Exception:
            continue
    if not res:
        raise ValueError("Could not fit a model on this data.")
    best = min(res, key=lambda r: r["wape"])
    sigma = float(np.std(best["_e"]))
    pred = np.clip(np.asarray(MODELS[best["model"]](y, horizon_days)), 0, None)
    dates = pd.date_range(s.index[-1] + pd.Timedelta(days=1), periods=horizon_days)

    hist = s.tail(90)
    out = {
        "sku": sku, "model": best["model"], "wape": best["wape"],
        "models": [{"model": r["model"], "wape": r["wape"]} for r in sorted(res, key=lambda r: r["wape"])],
        "history": [{"date": str(d.date()), "qty": float(v)} for d, v in hist.items()],
        "forecast": [{"date": str(d.date()), "qty": round(float(p), 1),
                      "low": round(float(max(0, p - Z * sigma)), 1), "high": round(float(p + Z * sigma), 1)}
                     for d, p in zip(dates, pred)],
        "total": int(round(pred.sum())), "horizon_days": horizon_days,
        "warning": "Less than 8 weeks of data, so the forecast may be less accurate." if n < 56 else None,
        "stock": None,
    }
    st = stock if sku == "ALL" else stock[stock.sku == sku]
    if not st.empty:
        cur = float(st.current_stock.sum())
        lead = float(st.lead_time_days.mean())
        daily = float(pred.mean())
        days_left = cur / daily if daily > 0 else None
        safety = Z * sigma * np.sqrt(lead)
        rop = daily * lead + safety
        order = max(0, int(round(daily * (lead + 7) + safety - cur)))
        if cur <= safety or (days_left is not None and days_left < lead):
            status = "Urgent"
        elif cur <= rop:
            status = "Reorder soon"
        elif days_left is None or days_left > 90:
            status = "Overstock"
        else:
            status = "OK"
        msg = {"Urgent": f"Stock runs out before a new order can arrive. Order {order} units now.",
               "Reorder soon": f"Stock is close to the reorder point. Plan to order {order} units.",
               "Overstock": "Stock is much higher than expected demand. Avoid new orders.",
               "OK": "Stock is enough for the forecast period."}[status]
        out["stock"] = {"current": int(cur), "lead_time_days": int(round(lead)),
                        "days_left": None if days_left is None else round(days_left, 1),
                        "safety_stock": int(round(safety)), "reorder_point": int(round(rop)),
                        "order_qty": order, "status": status, "message": msg}
    return out
