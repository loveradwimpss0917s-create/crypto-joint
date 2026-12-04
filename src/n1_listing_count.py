"""N1 power check, step 2: count new-listing events WITHOUT reading prices.

Reads only the public S3 *file listing* of data.binance.vision (file names, no contents):
first monthly 1d-kline archive per USDT-M perpetual = listing month.
Seal guard: any month after 2024-06 is discarded on read and never counted.
"""
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter

BASE = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
NS = {"s": "http://s3.amazonaws.com/doc/2006-03-01/"}
SEAL = "2024-06"
ARCHIVE_START = "2020-01"


def ls(prefix, delimiter="/"):
    out_p, out_k, marker = [], [], ""
    while True:
        q = urllib.parse.urlencode({"delimiter": delimiter, "prefix": prefix, "marker": marker})
        for i in range(4):
            try:
                x = ET.fromstring(urllib.request.urlopen(f"{BASE}?{q}", timeout=60).read())
                break
            except Exception:
                time.sleep(2 ** i)
        else:
            raise RuntimeError(prefix)
        out_p += [e.text for e in x.findall("s:CommonPrefixes/s:Prefix", NS)]
        out_k += [e.text for e in x.findall("s:Contents/s:Key", NS)]
        if x.findtext("s:IsTruncated", namespaces=NS) != "true":
            return out_p, out_k
        marker = (out_k or out_p)[-1]


def main():
    root = "data/futures/um/monthly/klines/"
    syms = [p[len(root):-1] for p in ls(root)[0]]
    perp = [s for s in syms if s.endswith("USDT") and "_" not in s]
    first = {}
    for s in perp:
        _, keys = ls(f"{root}{s}/1d/")
        months = sorted({m.group(1) for k in keys if (m := re.search(r"-(\d{4}-\d{2})\.zip$", k))})
        months = [m for m in months if m <= SEAL]  # seal guard
        if months:
            first[s] = months[0]
    print(f"USDT-M perpetual symbols in archive: {len(perp)}; with data <= {SEAL}: {len(first)}")

    pre = [s for s, m in first.items() if m == ARCHIVE_START]
    ev = {s: m for s, m in first.items() if m > ARCHIVE_START and s not in ("BTCUSDT", "ETHUSDT")}
    # re-denominated / multiplier contracts whose underlying already traded
    def base(s):
        return re.sub(r"^(1000000|100000|10000|1000|1M)", "", s)
    known = {base(s): m for s, m in first.items()}
    dup = {s for s in ev if base(s) != s and any(base(o) == base(s) and first[o] < ev[s] for o in first if o != s)}
    ev = {s: m for s, m in ev.items() if s not in dup}
    print(f"listed before archive start (excluded): {len(pre)}; multiplier re-listings excluded: {len(dup)} {sorted(dup)}")
    sure = {s: m for s, m in ev.items() if m <= "2024-04"}
    edge = {s: m for s, m in ev.items() if m == "2024-05"}
    print(f"events with exit <= 2024-06-30 (listing month <= 2024-04): {len(sure)}; 2024-05 boundary (depends on day): {len(edge)}")
    print("by year:", dict(sorted(Counter(m[:4] for m in sure.values()).items())))
    print("by half-year:", dict(sorted(Counter(m[:4] + ("H1" if m[5:] <= "06" else "H2") for m in sure.values()).items())))
    print("NOTE: zero-volume-day and ticker-rename exclusions need price/volume data and are NOT applied.")


if __name__ == "__main__":
    sys.exit(main())
