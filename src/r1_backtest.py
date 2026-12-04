"""【Claude】R1 backtest (T-006, Issue #12).

Frozen spec : prereg/R1-round-number-breakthrough_2026-12-04.md (commit 8c574a3)
Impl. notes : prereg/R1-implementation-notes_2026-12-04.md       (commit 9b577cd)
No parameter changes, no extra search. Exploration period only; any row at/after
2024-07-01 00:00 UTC raises (seal guard).

Usage: python3 -I src/r1_backtest.py
"""
import csv
import io
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone

import numpy as np
import pandas as pd

SYMBOLS = {"BTCUSDT": 1000, "ETHUSDT": 100}
BASE_H, BASE_C = 5, 24
PLATEAU = [(4, 24), (6, 24), (5, 19), (5, 29)]          # criterion (one-at-a-time)
CORNERS = [(4, 19), (4, 29), (6, 19), (6, 29)]          # reference only
COST = 0.0016
HOUR_MS = 3_600_000
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/futures/um/monthly"
KL_URL = S3 + "/klines/{s}/1h/{s}-1h-{y}-{m:02d}.zip"
FR_URL = S3 + "/fundingRate/{s}/{s}-fundingRate-{y}-{m:02d}.zip"


def months():
    y, m = 2020, 1
    while (y, m) <= (2024, 6):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def fetch_rows(url_tmpl, sym):
    out = []
    for y, m in months():
        raw = urllib.request.urlopen(url_tmpl.format(s=sym, y=y, m=m), timeout=120).read()
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            text = z.read(z.namelist()[0]).decode()
        for r in csv.reader(io.StringIO(text)):
            if r and r[0].isdigit():
                if int(r[0]) >= SEAL_MS:
                    raise RuntimeError(f"{sym}: row at/after 2024-07-01 — seal guard")
                out.append(r)
    return out


def load(sym):
    kl = sorted((int(r[0]), float(r[1]), float(r[4])) for r in fetch_rows(KL_URL, sym))
    fr = sorted((int(r[0]), float(r[-1])) for r in fetch_rows(FR_URL, sym))
    t = np.array([k[0] for k in kl])
    assert (np.diff(t) == HOUR_MS).all(), f"{sym}: non-1h gap"
    return t, np.array([k[1] for k in kl]), np.array([k[2] for k in kl]), fr


def trades(t, op, cl, fr, grid, H, C):
    """Same event logic as src/r1_event_count.py; returns per-trade records."""
    fr_t = np.array([x[0] for x in fr]); fr_r = np.array([x[1] for x in fr])
    last_seen, busy_until, out = {}, -1, []
    n = len(t)
    for k in range(n - 1):
        c0, c1 = cl[k], cl[k + 1]
        if c1 > c0:
            lo, hi, d = int(c0 // grid) + 1, int(c1 // grid), 1
        elif c1 < c0:
            lo, hi, d = int(c1 // grid) + 1, int(c0 // grid), -1
        else:
            continue
        if lo > hi:
            continue
        level = hi if d == 1 else lo
        t1 = t[k + 1]
        if level in last_seen and t1 - last_seen[level] < C * HOUR_MS:
            continue
        last_seen[level] = t1
        ei, xi = k + 2, k + 2 + H
        if xi >= n:          # exit bar not inside exploration data -> excluded
            continue
        if t[ei] < busy_until:
            continue
        busy_until = t[xi]
        price = d * (op[xi] / op[ei] - 1)
        m = (fr_t >= t[ei]) & (fr_t < t[xi])
        fund = float(-d * fr_r[m].sum())
        out.append((t[ei], t[xi], d, price, fund))
    df = pd.DataFrame(out, columns=["t_entry", "t_exit", "dir", "price", "fr"])
    df["cost"] = COST
    df["net"] = df.price + df.fr - df.cost
    return df


def stats(df):
    n = len(df); x = df.net
    return dict(n=n, mean_bp=x.mean() * 1e4, t=x.mean() / x.std(ddof=1) * np.sqrt(n),
                win=(x > 0).mean(), price_minus_cost_bp=(df.price - df.cost).mean() * 1e4,
                price_bp=df.price.mean() * 1e4, fr_bp=df.fr.mean() * 1e4,
                worst_trade=x.min())


def daily(df_by_sym, days):
    sleeves = []
    for df in df_by_sym.values():
        d = pd.to_datetime(df.t_exit, unit="ms", utc=True).dt.floor("D")
        sleeves.append(df.net.groupby(d).sum().reindex(days, fill_value=0.0))
    return 0.5 * sleeves[0] + 0.5 * sleeves[1]


def mdd(r):
    eq = (1 + r).cumprod(); dd = eq / eq.cummax() - 1
    return dd.min(), dd.idxmin()


def main():
    data = {s: load(s) for s in SYMBOLS}
    days = pd.date_range("2020-01-01", "2024-06-30", freq="D", tz="UTC")

    def run(H, C):
        per = {s: trades(*data[s], SYMBOLS[s], H, C) for s in SYMBOLS}
        return per, pd.concat(per.values()).sort_values("t_entry").reset_index(drop=True)

    per, pool = run(BASE_H, BASE_C)
    s = stats(pool)
    print(f"# BASE H={BASE_H} C={BASE_C}")
    print("pooled:", {k: round(v, 4) for k, v in s.items()})
    for sym, df in per.items():
        print(sym, {k: round(v, 4) for k, v in stats(df).items()})
    for dn, dv in (("up", 1), ("down", -1)):
        print(dn, {k: round(v, 4) for k, v in stats(pool[pool.dir == dv]).items()})
    for sym, df in per.items():
        for dn, dv in (("up", 1), ("down", -1)):
            print(sym, dn, {k: round(v, 4) for k, v in stats(df[df.dir == dv]).items()})
    blocks = np.array_split(pool.net.values, 5)
    bm = [b.mean() * 1e4 for b in blocks]
    print("5-split mean_bp:", [round(v, 2) for v in bm], "positive:", sum(v > 0 for v in bm), "/5")
    yr = pool.groupby(pd.to_datetime(pool.t_entry, unit="ms", utc=True).dt.year).net
    print("by year: n", yr.size().to_dict(), "mean_bp", (yr.mean() * 1e4).round(2).to_dict())

    print("\n# PLATEAU (criterion, one-at-a-time)")
    plateau_pos = 0
    for H, C in PLATEAU:
        st = stats(run(H, C)[1]); plateau_pos += st["mean_bp"] > 0
        print(f"H={H} C={C}", {k: round(v, 4) for k, v in st.items()})
    print("# CORNERS (reference only)")
    for H, C in CORNERS:
        print(f"H={H} C={C}", {k: round(v, 4) for k, v in stats(run(H, C)[1]).items()})

    port = daily(per, days)
    lo, at = mdd(port)
    print("\n# DAILY PORTFOLIO (50/50 sleeves, exit-date attribution)")
    print(f"days {len(port)}, total {((1 + port).prod() - 1) * 100:+.2f}%, MaxDD {lo * 100:.2f}% (trough {at.date()}), "
          f"worst day {port.min() * 100:+.2f}% ({port.idxmin().date()}), "
          f"weekly Sharpe {(lambda w: w.mean() / w.std() * np.sqrt(52))((1 + port).resample('W-SUN').prod() - 1):.2f}")

    # overlap: B1-03 (weekly Tue windows, T-002 method)
    b = pd.read_csv("data/batch1_returns.csv", parse_dates=["date"])
    b = b[b.strategy == "B1-03"].set_index("date").net_return.sort_index()
    rw = pd.Series([(1 + port[(port.index >= t0) & (port.index < t0 + pd.Timedelta("7D"))]).prod() - 1 for t0 in b.index],
                   index=b.index)
    combo = 0.5 * b + 0.5 * rw
    print("\n# OVERLAP B1-03 (weekly, n=%d)" % len(b))
    print(f"corr {b.corr(rw):.3f}; MaxDD: R1 {mdd(rw)[0]*100:.2f}%, B1-03 {mdd(b)[0]*100:.2f}%, 50/50 {mdd(combo)[0]*100:.2f}%, "
          f"B1-03 50%+cash {mdd(0.5*b)[0]*100:.2f}%, R1 50%+cash {mdd(0.5*rw)[0]*100:.2f}%")

    # overlap: F1 BTC (daily, T-003 method)
    e = pd.read_csv("data/f1_equity_BTCUSDT.csv", parse_dates=["date"]).set_index("date").equity.sort_index()
    f = e / e.shift(1).fillna(100_000.0) - 1
    f.index = f.index.tz_localize("UTC")
    j = pd.concat({"R1": port, "F1": f}, axis=1, join="inner")
    combo = 0.5 * j.R1 + 0.5 * j.F1
    print("# OVERLAP F1 BTC (daily, n=%d)" % len(j))
    print(f"corr {j.R1.corr(j.F1):.3f}; MaxDD: R1 {mdd(j.R1)[0]*100:.2f}%, F1 {mdd(j.F1)[0]*100:.2f}%, 50/50 {mdd(combo)[0]*100:.2f}%, "
          f"R1 50%+cash {mdd(0.5*j.R1)[0]*100:.2f}%, F1 50%+cash {mdd(0.5*j.F1)[0]*100:.2f}%")

    pool.to_csv(sys.argv[1] if len(sys.argv) > 1 else "results/T-006-R1-trades.csv", index=False)


if __name__ == "__main__":
    main()
