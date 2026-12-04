"""【Claude】R1 power check: count round-number crossing events ONLY.

Approved procedure (results/T-005-verdict.md, item 2):
- Output is counts only (per symbol, per year, per direction). No returns, no price
  moves, no prices are computed or printed.
- Data later than 2024-06-30 is never requested; any row after that raises an error.

Definitions are copied from prereg/DRAFT_R1-round-number-breakthrough.md §3-4
(H = 5 hours, C = 24 hours, grid BTC 1000 / ETH 100, 1h closes).

Usage: python3 -I src/r1_event_count.py <empty work dir for downloads>
"""
import csv
import io
import sys
import urllib.request
import zipfile
from collections import Counter
from datetime import datetime, timezone

SYMBOLS = {"BTCUSDT": 1000, "ETHUSDT": 100}
H_HOURS, C_HOURS = 5, 24
START, END_MONTH = (2020, 1), (2024, 6)
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)  # first sealed ms
HOUR_MS = 3_600_000
URL = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/futures/um/monthly/klines/{s}/1h/{s}-1h-{y}-{m:02d}.zip"


def months():
    y, m = START
    while (y, m) <= END_MONTH:
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def load(sym):
    """Return list of (open_time_ms, close) for 1h bars, seal-checked."""
    rows = []
    for y, m in months():
        raw = urllib.request.urlopen(URL.format(s=sym, y=y, m=m), timeout=120).read()
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            text = z.read(z.namelist()[0]).decode()
        for r in csv.reader(io.StringIO(text)):
            if not r or not r[0].isdigit():
                continue  # header row
            t = int(r[0])
            if t >= SEAL_MS:
                raise RuntimeError(f"{sym}: row at/after 2024-07-01 encountered — seal guard")
            rows.append((t, float(r[4])))
    rows.sort()
    return rows


def count(sym, grid, rows):
    gaps = sum(1 for a, b in zip(rows, rows[1:]) if b[0] - a[0] != HOUR_MS)
    last_end = rows[-1][0] + HOUR_MS  # end of data
    last_seen = {}  # level -> time of last event (any direction)
    busy_until = -1
    ev, tr, skipped_hold, skipped_tail = Counter(), Counter(), 0, 0
    for (t0, c0), (t1, c1) in zip(rows, rows[1:]):
        # level index k means price k*grid
        if c1 > c0:  # up: c0 < L <= c1
            lo, hi, d = int(c0 // grid) + 1, int(c1 // grid), "up"
        elif c1 < c0:  # down ("the reverse"): c1 < L <= c0
            lo, hi, d = int(c1 // grid) + 1, int(c0 // grid), "down"
        else:
            continue
        if lo > hi:
            continue
        level = hi if d == "up" else lo  # the crossed level nearest to the new close
        if level in last_seen and t1 - last_seen[level] < C_HOURS * HOUR_MS:
            continue
        last_seen[level] = t1
        year = datetime.fromtimestamp(t1 / 1000, timezone.utc).year
        ev[(year, d)] += 1
        entry = t1 + HOUR_MS  # next bar open
        exit_ = entry + H_HOURS * HOUR_MS
        if exit_ > last_end:
            skipped_tail += 1
            continue
        if entry < busy_until:
            skipped_hold += 1
            continue
        busy_until = exit_
        tr[(year, d)] += 1
    return ev, tr, skipped_hold, skipped_tail, gaps, len(rows)


def main():
    pool = 0
    for sym, grid in SYMBOLS.items():
        rows = load(sym)
        ev, tr, sh, st, gaps, n = count(sym, grid, rows)
        print(f"== {sym} (grid {grid}): bars {n}, non-1h gaps {gaps}")
        print(f"   events after C-dedup: {sum(ev.values())}  trades: {sum(tr.values())}  "
              f"(ignored while holding: {sh}, exit past 2024-06-30: {st})")
        for y in sorted({k[0] for k in ev}):
            print(f"   {y}: trades up {tr[(y, 'up')]}, down {tr[(y, 'down')]}")
        pool += sum(tr.values())
    print(f"POOLED trades (BTC+ETH): {pool}  threshold 517 -> {'MET' if pool >= 517 else 'NOT MET'}")


if __name__ == "__main__":
    main()
