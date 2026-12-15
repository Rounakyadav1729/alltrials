"""Creates sample_data/sales.csv and sample_data/stock.csv (run once)."""
import numpy as np, pandas as pd
np.random.seed(7)
dates = pd.date_range("2025-01-01", "2026-12-10", freq="D")
# sku: (product, daily base, price, current stock, lead days, last sale date or None)
P = {
    "A101": ("Rice 5kg", 40, 320, 120, 7, None),        # fast seller, stock very low
    "B202": ("Oil 1L", 25, 150, 4000, 5, None),         # overstock
    "C303": ("Sugar 1kg", 30, 48, 220, 6, None),        # reorder soon
    "D404": ("Tea 250g", 18, 130, 90, 10, None),        # urgent
    "E505": ("Atta 10kg", 22, 410, 900, 7, None),       # healthy
    "F606": ("Salt 1kg", 35, 22, 600, 4, None),         # healthy
    "G707": ("Biscuit pack", 50, 10, 12000, 5, None),   # overstock
    "H808": ("Soap bar", 15, 45, 800, 7, "2026-09-30"), # dead stock
}
OWNERS = {"A101": "ramesh@example.com", "B202": "ramesh@example.com", "C303": "sunita@example.com", "D404": "sunita@example.com",
          "E505": "ramesh@example.com", "F606": "sunita@example.com", "G707": "ramesh@example.com", "H808": ""}  # H808: no owner
rows = []
for sku, (name, base, price, _, _, last) in P.items():
    for d in dates:
        if last and d > pd.Timestamp(last):
            continue
        m = (1.3 if d.month in (10, 11) else 1.0) * (1.2 if d.weekday() >= 5 else 1.0)
        m *= 1 + (d - dates[0]).days / 1800
        q = max(0, int(np.random.normal(base * m, base * 0.2)))
        rows.append([d.date(), sku, name, q, price])
pd.DataFrame(rows, columns=["date", "sku", "product", "qty", "price"]).to_csv("sample_data/sales.csv", index=False)
pd.DataFrame([[k, v[3], v[4], OWNERS[k]] for k, v in P.items()], columns=["sku", "current_stock", "lead_time_days", "owner_email"]).to_csv("sample_data/stock.csv", index=False)
print("sample data created")
