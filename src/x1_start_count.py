"""【Claude】X1 (T-017 で方法を宣言、実行は T-018): 「ユニバースが 15 銘柄以上になる週」をファイル一覧だけで数える。

- 見るのは S3 の一覧 (ファイル名) だけ。価格・出来高のファイルは取得しない。
- 対象: data/spot/monthly/klines/ の直下で、名前が USDT で終わるペア。
  除外 (実装メモ A-4・A-5): ステーブルコイン・法定通貨連動、レバレッジトークン (UP/DOWN・BULL/BEAR の対)。
- 各ペアの日足 (1d) の月次ファイル名から、最初の月と最後の月を得る。2024-07 以降の月は数えない。
- 各週のシグナル日 d (月曜) で、次を満たすペアを数える (月単位の近似。安全側):
    最初の月の翌月の 1 日 ≤ d − L   (上場した月は、月の途中から始まるため使わない)
    最後の月 ≥ d の月               (d の月にもファイルがある)
- 出力: L = 24 / 30 / 36 それぞれについて、数が 15 以上になる最初の週 (火曜) と、そこから 2024-06-18 までの週数。
  途中で 15 を下回る週があれば、その数も出す。銘柄ごとの数は、週の数の推移 (年ごとの最小・最大) だけを出す。

実行: python3 -I src/x1_start_count.py
"""
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import pandas as pd

S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
PREFIX = "data/spot/monthly/klines/"
NS = {"s": "http://s3.amazonaws.com/doc/2006-03-01/"}
STABLE = {"USDC", "TUSD", "PAX", "USDP", "BUSD", "DAI", "FDUSD", "USDS", "USDSB", "SUSD", "UST", "USTC",
          "EUR", "GBP", "AUD", "BRL", "TRY", "RUB", "BIDR", "IDRT", "BVND", "PAXG"}
LAST_MONTH = (2024, 6)
MIN_UNIVERSE = 15
LS = [24, 30, 36]
FIRST_T, LAST_T = pd.Timestamp("2018-01-09"), pd.Timestamp("2024-06-18")


def get(url):
    for attempt in range(5):
        try:
            return urllib.request.urlopen(url, timeout=120).read()
        except urllib.error.HTTPError:
            raise
        except Exception:
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def list_s3(prefix, delimiter="/"):
    """S3 の一覧 (ファイル名と下位のフォルダ名だけ)。"""
    keys, prefixes, token = [], [], None
    while True:
        q = {"list-type": "2", "prefix": prefix, "delimiter": delimiter}
        if token:
            q["continuation-token"] = token
        root = ET.fromstring(get(S3 + "/?" + urllib.parse.urlencode(q)))
        keys += [e.text for e in root.findall("s:Contents/s:Key", NS)]
        prefixes += [e.text for e in root.findall("s:CommonPrefixes/s:Prefix", NS)]
        if root.findtext("s:IsTruncated", namespaces=NS) != "true":
            return keys, prefixes
        token = root.findtext("s:NextContinuationToken", namespaces=NS)


def bases(symbols):
    b = {s[:-4] for s in symbols}
    lev = set()
    for x in b:
        for a, c in (("UP", "DOWN"), ("BULL", "BEAR")):
            if x.endswith(a) and x[: -len(a)] + c in b:
                lev |= {x, x[: -len(a)] + c}
    return {x for x in b if x not in STABLE and x not in lev}


def main():
    _, pre = list_s3(PREFIX)
    syms = [p[len(PREFIX):].strip("/") for p in pre]
    syms = [s for s in syms if s.endswith("USDT") and len(s) > 4]
    keep = bases(syms)
    span = {}
    pat = re.compile(r"-1d-(\d{4})-(\d{2})\.zip$")
    for s in sorted(syms):
        if s[:-4] not in keep:
            continue
        keys, _ = list_s3(f"{PREFIX}{s}/1d/", delimiter="")
        ms = sorted({(int(m.group(1)), int(m.group(2))) for k in keys if (m := pat.search(k))})
        ms = [m for m in ms if m <= LAST_MONTH]
        if ms:
            span[s] = (pd.Timestamp(*ms[0], 1), pd.Timestamp(*ms[-1], 1))
    print(f"USDT ペア (除外後、2024-06 までにファイルあり): {len(span)}")
    for L in LS:
        counts = {}
        for t in pd.date_range(FIRST_T, LAST_T, freq="W-TUE"):
            d = t - pd.Timedelta("1D")
            a = d - pd.Timedelta(days=L)
            dm = pd.Timestamp(d.year, d.month, 1)
            counts[t] = sum(1 for f, l in span.values() if f + pd.DateOffset(months=1) <= a and l >= dm)
        c = pd.Series(counts)
        ok = c[c >= MIN_UNIVERSE]
        if ok.empty:
            print(f"L={L}: 15 銘柄以上の週なし")
            continue
        first = ok.index[0]
        after = c[c.index >= first]
        print(f"L={L}: 最初の週 {first.date()}、そこからの週数 {len(after)}、うち 15 未満の週 {int((after < MIN_UNIVERSE).sum())}")
        print("   年ごとの銘柄数 (最小〜最大):", {y: f"{int(v.min())}〜{int(v.max())}" for y, v in c.groupby(c.index.year)})


if __name__ == "__main__":
    main()
