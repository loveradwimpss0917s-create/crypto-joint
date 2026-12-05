"""【Claude】V1 power check: count perp-volume-share spike events ONLY.

Approved procedure (results/T-007-verdict.md §2, Issue #14 method declaration):
- Reads ONLY column 0 (open time) and column 7 (quote asset volume) of daily klines
  (USDT-M perpetual and spot). Open/high/low/close are never read. Funding is not read.
- Output is counts only (per symbol x year, per month, pooled). No ratio values, no
  volumes, no returns, no direction are printed.
- Only 2020-01..2024-06 monthly files are requested; any row at/after 2024-07-01 raises.
- One setting only: k = 2.0, L = 30 days, H = 5 days (prereg/DRAFT_V1-perp-volume-share-spike.md §3-4).
- Fix condition: pooled trades >= 654.

Usage: python3 -I src/v1_event_count.py
"""
import csv
import http.client
import io
import time
import urllib.error
import urllib.request
import zipfile
from collections import Counter
from datetime import datetime, timezone
from statistics import median

COINS = ["ETH", "BNB", "XRP", "ADA", "DOGE", "SOL", "LINK", "AVAX", "DOT", "LTC",
         "BCH", "ETC", "TRX", "XLM", "EOS", "ATOM", "NEAR", "UNI", "FIL"]
K, L_DAYS, H_DAYS = 2.0, 30, 5
NEEDED = 654
DAY_MS = 86_400_000
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data"
URLS = {"perp": S3 + "/futures/um/monthly/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip",
        "spot": S3 + "/spot/monthly/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip"}


def months():
    y, m = 2020, 1
    while (y, m) <= (2024, 6):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def to_ms(raw):
    t = int(raw)
    return t // 1000 if t > 10**14 else t  # spot files switched to microseconds in 2025; guard anyway


def fetch(url):
    """Download with up to 4 retries on transient network errors (no change to what is read)."""
    for attempt in range(5):
        try:
            return urllib.request.urlopen(url, timeout=120).read()
        except urllib.error.HTTPError:
            raise  # 404 etc. handled by caller; never retried
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def load_qv(kind, sym):
    """Return {day_open_ms: quote_volume} using columns 0 and 7 only."""
    out = {}
    for y, m in months():
        try:
            raw = fetch(URLS[kind].format(s=sym, y=y, m=m))
        except urllib.error.HTTPError as e:
            if e.code == 404:  # not listed yet in that month
                continue
            raise
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            text = z.read(z.namelist()[0]).decode()
        for r in csv.reader(io.StringIO(text)):
            if not r or not r[0].isdigit():
                continue  # header
            t = to_ms(r[0])
            if t >= SEAL_MS:
                raise RuntimeError(f"{kind} {sym}: row at/after 2024-07-01 — seal guard")
            out[t] = float(r[7])
    return out


def count(perp, spot):
    """Events / trades per draft §3. perp, spot: {day_ms: quote volume}."""
    days = sorted(set(perp) | set(spot))
    ratio = {}
    for d in days:
        p, s = perp.get(d), spot.get(d)
        if p and s:  # missing or zero on either side -> no R for that day
            ratio[d] = p / s
    ev, tr, held = Counter(), Counter(), 0
    busy_until = -1
    for d in days:
        if d not in ratio:
            continue
        prev = [d - i * DAY_MS for i in range(1, L_DAYS + 1)]
        if not all(x in ratio for x in prev):
            continue  # full L-day history required
        if ratio[d] < K * median(ratio[x] for x in prev):
            continue
        y = datetime.fromtimestamp(d / 1000, timezone.utc)
        ev[(y.year, y.month)] += 1
        entry = d + DAY_MS
        exit_ = entry + H_DAYS * DAY_MS
        if exit_ >= SEAL_MS:
            continue  # exit on/after 2024-07-01 not counted
        if entry < busy_until:
            held += 1
            continue
        busy_until = exit_
        tr[(y.year, y.month)] += 1
    return ev, tr, held


def main():
    tot_ev, tot_tr, pooled = Counter(), Counter(), 0
    for c in COINS:
        sym = c + "USDT"
        ev, tr, held = count(load_qv("perp", sym), load_qv("spot", sym))
        yrs = sorted({k[0] for k in ev})
        by_year = ", ".join(f"{y}: ev {sum(v for k, v in ev.items() if k[0] == y)} / tr "
                            f"{sum(v for k, v in tr.items() if k[0] == y)}" for y in yrs)
        print(f"{sym}: events {sum(ev.values())}, trades {sum(tr.values())}, ignored while holding {held} | {by_year}")
        tot_ev.update(ev); tot_tr.update(tr); pooled += sum(tr.values())
    print("MONTHLY trades (all coins):")
    for ym in sorted(tot_tr | tot_ev):
        print(f"  {ym[0]}-{ym[1]:02d}: events {tot_ev[ym]}, trades {tot_tr[ym]}")
    print(f"POOLED trades: {pooled}  needed {NEEDED} -> {'MET' if pooled >= NEEDED else 'NOT MET'}")


if __name__ == "__main__":
    main()
