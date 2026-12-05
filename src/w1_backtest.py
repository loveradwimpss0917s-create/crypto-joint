"""【Claude】W1 backtest (T-009, Issue #19).

Frozen spec : prereg/W1-avg-trade-size-xs_2026-12-05.md   (commit 711586e)
Impl. notes : prereg/W1-implementation-notes_2026-12-05.md (commit a77e296)
No parameter changes, no extra search. Exploration period only; any row at/after
2024-07-01 00:00 UTC raises (seal guard).

Usage: python3 -I src/w1_backtest.py
"""
import csv
import http.client
import io
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone

import numpy as np
import pandas as pd

COINS = ["BTC", "ETH", "BNB", "XRP", "ADA", "DOGE", "SOL", "LINK", "AVAX", "DOT", "LTC",
         "BCH", "ETC", "TRX", "XLM", "EOS", "ATOM", "NEAR", "UNI", "FIL"]
MAJORS = {"BTC", "ETH"}
BASE_A, BASE_B = 30, 180
PLATEAU = [(24, 180), (36, 180), (30, 144), (30, 216)]
N_LEG, MIN_COINS = 3, 6
LAST_ENTRY = pd.Timestamp("2024-06-18", tz="UTC")
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/futures/um/monthly"
KL_URL = S3 + "/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip"
FR_URL = S3 + "/fundingRate/{s}/{s}-fundingRate-{y}-{m:02d}.zip"
DAY = pd.Timedelta("1D")


def cost_of(coin):
    return 0.0008 if coin in MAJORS else 0.0010


# ---------------------------------------------------------------- data
def months():
    y, m = 2020, 1
    while (y, m) <= (2024, 6):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def fetch(url):
    for attempt in range(5):
        try:
            return urllib.request.urlopen(url, timeout=120).read()
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def rows(tmpl, sym):
    out = []
    for y, m in months():
        try:
            raw = fetch(tmpl.format(s=sym, y=y, m=m))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            text = z.read(z.namelist()[0]).decode()
        for r in csv.reader(io.StringIO(text)):
            if r and r[0].isdigit():
                if int(r[0]) >= SEAL_MS:
                    raise RuntimeError(f"{sym}: row at/after 2024-07-01 — seal guard")
                out.append(r)
    return out


def load():
    """Returns kl: {coin: DataFrame(index=day, open, qv, n)}, fr: {coin: Series(rate, index=time)}."""
    kl, fr = {}, {}
    for c in COINS:
        s = c + "USDT"
        k = pd.DataFrame([(int(r[0]), float(r[1]), float(r[7]), float(r[8])) for r in rows(KL_URL, s)],
                         columns=["t", "open", "qv", "n"])
        k.index = pd.to_datetime(k.t, unit="ms", utc=True)
        kl[c] = k[["open", "qv", "n"]].sort_index()
        f = pd.DataFrame([(int(r[0]), float(r[-1])) for r in rows(FR_URL, s)], columns=["t", "rate"])
        fr[c] = pd.Series(f.rate.values, index=pd.to_datetime(f.t, unit="ms", utc=True)).sort_index()
    return kl, fr


# ---------------------------------------------------------------- strategy
def score(k, d, A, B):
    """S for coin frame k at signal day d (Monday 00:00 UTC); None if not eligible."""
    days = pd.date_range(d - (B - 1) * DAY, d, freq="D")
    if not days.isin(k.index).all():
        return None
    w = k.loc[days]
    if (w.n <= 0).any():
        return None
    a = w.iloc[-A:]
    return (a.qv.sum() / a.n.sum()) / (w.qv.sum() / w.n.sum())


def run(kl, fr, A, B, start=pd.Timestamp("2020-01-07", tz="UTC")):
    """Weekly records, one per Tuesday from `start` to LAST_ENTRY (traded or skipped)."""
    weeks = []
    for t in pd.date_range(start, LAST_ENTRY, freq="W-TUE"):
        d, x = t - DAY, t + 7 * DAY
        sc = {}
        for c, k in kl.items():
            if t not in k.index or x not in k.index:
                continue
            s = score(k, d, A, B)
            if s is not None:
                sc[c] = s
        if len(sc) < MIN_COINS:
            weeks.append(dict(t=t, traded=False, w={}))
            continue
        order = sorted(sc, key=lambda c: (-sc[c], c))
        w = {c: 1 / 6 for c in order[:N_LEG]}
        w.update({c: -1 / 6 for c in order[-N_LEG:]})
        price = {c: wi * (kl[c].at[x, "open"] / kl[c].at[t, "open"] - 1) for c, wi in w.items()}
        fund = {c: float(-wi * fr[c][(fr[c].index >= t) & (fr[c].index < x)].sum()) for c, wi in w.items()}
        weeks.append(dict(t=t, traded=True, w=w, price=price, fund=fund))
    # trim leading untraded weeks
    while weeks and not weeks[0]["traded"]:
        weeks.pop(0)
    # turnover costs
    for i, wk in enumerate(weeks):
        if not wk["traded"]:
            continue
        prev = weeks[i - 1]["w"] if i > 0 and weeks[i - 1]["traded"] else {}
        nxt_traded = i + 1 < len(weeks) and weeks[i + 1]["traded"]
        cost = {}
        for c in set(prev) | set(wk["w"]):
            cost[c] = abs(wk["w"].get(c, 0.0) - prev.get(c, 0.0)) * cost_of(c)
        if not nxt_traded:
            for c, wi in wk["w"].items():
                cost[c] = cost.get(c, 0.0) + abs(wi) * cost_of(c)
        wk["cost"] = cost
    recs = []
    for wk in weeks:
        if not wk["traded"]:
            recs.append(dict(t=wk["t"], traded=False))
            continue
        w, p, f, k = wk["w"], wk["price"], wk["fund"], wk["cost"]
        r = dict(t=wk["t"], traded=True, price=sum(p.values()), fr=sum(f.values()), cost=sum(k.values()),
                 long_price=sum(v for c, v in p.items() if w[c] > 0), short_price=sum(v for c, v in p.items() if w[c] < 0),
                 long_fr=sum(v for c, v in f.items() if w[c] > 0), short_fr=sum(v for c, v in f.items() if w[c] < 0),
                 longs=",".join(c for c in w if w[c] > 0), shorts=",".join(c for c in w if w[c] < 0))
        # cost per leg: turnover attributable to coins in the long / short leg this week (exits: by previous sign)
        r["long_cost"] = sum(v for c, v in k.items() if w.get(c, 0) > 0 or (w.get(c, 0) == 0 and _prev_sign(weeks, wk, c) > 0))
        r["short_cost"] = r["cost"] - r["long_cost"]
        r["net"] = r["price"] + r["fr"] - r["cost"]
        recs.append(r)
    if not recs:
        return pd.DataFrame(columns=["traded"])
    return pd.DataFrame(recs).set_index("t")


def _prev_sign(weeks, wk, c):
    i = weeks.index(wk)
    if i > 0 and weeks[i - 1]["traded"]:
        return np.sign(weeks[i - 1]["w"].get(c, 0.0))
    return 0.0


# ---------------------------------------------------------------- reporting
def mdd(r):
    eq = (1 + r).cumprod()
    return (eq / eq.cummax() - 1).min()


def summary(df):
    x = df[df.traded].net
    n = len(x)
    return dict(n=n, mean_bp=x.mean() * 1e4, t=x.mean() / x.std(ddof=1) * np.sqrt(n), win=(x > 0).mean(),
                price_minus_cost_bp=(df[df.traded].price - df[df.traded].cost).mean() * 1e4,
                price_bp=df[df.traded].price.mean() * 1e4, fr_bp=df[df.traded].fr.mean() * 1e4,
                cost_bp=df[df.traded].cost.mean() * 1e4)


def fmt(d):
    return {k: (round(float(v), 4) if not isinstance(v, (int, np.integer)) else int(v)) for k, v in d.items()}


def main():
    kl, fr = load()
    base = run(kl, fr, BASE_A, BASE_B)
    tr = base[base.traded]
    x = tr.net
    print(f"# BASE A={BASE_A} B={BASE_B}")
    print("first/last traded week:", tr.index[0].date(), tr.index[-1].date(),
          "| weeks in range:", len(base), "| not traded (<6 coins):", int((~base.traded).sum()))
    print("summary:", fmt(summary(base)))
    blocks = np.array_split(x.values, 5)
    bm = [b.mean() * 1e4 for b in blocks]
    print("5-split mean_bp:", [round(v, 2) for v in bm], "positive:", sum(v > 0 for v in bm), "/5")
    print(f"total {((1 + x).prod() - 1) * 100:+.2f}%, MaxDD {mdd(x) * 100:.2f}%, worst week {x.min() * 100:+.2f}% "
          f"({x.idxmin().date()}), best week {x.max() * 100:+.2f}%, weekly Sharpe(x√52) {x.mean() / x.std() * np.sqrt(52):.3f}")
    print("legs (mean bp/week): long price {:.2f} fr {:.2f} cost {:.2f} net {:.2f} | short price {:.2f} fr {:.2f} cost {:.2f} net {:.2f}".format(
        *(tr[c].mean() * 1e4 for c in ["long_price", "long_fr", "long_cost"]),
        (tr.long_price + tr.long_fr - tr.long_cost).mean() * 1e4,
        *(tr[c].mean() * 1e4 for c in ["short_price", "short_fr", "short_cost"]),
        (tr.short_price + tr.short_fr - tr.short_cost).mean() * 1e4))
    g = tr.groupby(tr.index.year)
    print("by year:", {y: dict(n=len(v), mean_bp=round(v.net.mean() * 1e4, 2), total_pct=round(((1 + v.net).prod() - 1) * 100, 2))
                       for y, v in g})

    print("\n# PLATEAU (criterion, one-at-a-time)")
    for A, B in PLATEAU:
        print(f"A={A} B={B}", fmt(summary(run(kl, fr, A, B))))

    # overlap B1-03 (same Tuesday keys)
    b = pd.read_csv("data/batch1_returns.csv")
    b = b[b.strategy == "B1-03"]
    b = pd.Series(b.net_return.values, index=pd.to_datetime(b.date, utc=True))
    j = pd.concat({"W1": x, "B1": b}, axis=1, join="inner")
    print(f"\n# OVERLAP B1-03 (weekly, common n={len(j)})")
    print(f"corr {j.W1.corr(j.B1):.3f}; MaxDD: W1 {mdd(j.W1)*100:.2f}%, B1-03 {mdd(j.B1)*100:.2f}%, 50/50 {mdd(0.5*j.W1+0.5*j.B1)*100:.2f}%, "
          f"W1 50%+cash {mdd(0.5*j.W1)*100:.2f}%, B1-03 50%+cash {mdd(0.5*j.B1)*100:.2f}%")

    # overlap F1 BTC (weekly compounding of daily returns, Tue..Mon)
    e = pd.read_csv("data/f1_equity_BTCUSDT.csv", parse_dates=["date"]).set_index("date").equity.sort_index()
    f = e / e.shift(1).fillna(100_000.0) - 1
    f.index = f.index.tz_localize("UTC")
    fw = pd.Series({t: (1 + f[(f.index >= t) & (f.index < t + 7 * DAY)]).prod() - 1 for t in x.index})
    j = pd.concat({"W1": x, "F1": fw}, axis=1, join="inner")
    print(f"# OVERLAP F1 BTC (weekly, common n={len(j)})")
    print(f"corr {j.W1.corr(j.F1):.3f}; MaxDD: W1 {mdd(j.W1)*100:.2f}%, F1 {mdd(j.F1)*100:.2f}%, 50/50 {mdd(0.5*j.W1+0.5*j.F1)*100:.2f}%, "
          f"W1 50%+cash {mdd(0.5*j.W1)*100:.2f}%, F1 50%+cash {mdd(0.5*j.F1)*100:.2f}%")

    base.to_csv(sys.argv[1] if len(sys.argv) > 1 else "results/T-009-W1-weeks.csv")


if __name__ == "__main__":
    main()
