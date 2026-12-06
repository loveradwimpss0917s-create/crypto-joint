"""【Claude】T-024 (Issue #45): L1 (前日高値・安値のスイープ後の反転) の件数確認。損益は計算しない。

固定した事前登録: prereg/L1-sweep-reversal_2026-12-06.md (§3 のシグナル、§4 の損切りの距離の見送り、§9 の封印)。
数えるもの (本体 B=60 分・H=720 分・m=0.5、台地 6 通りも同じ方法で):
  - 高値側・安値側の「最初に抜けた足」の数と、その内訳
      シグナル (終値がレンジ内) / ブレイクの定着 (終値が外) / 両側を同じ足で抜けた (両側とも見送り)
  - 損切りの距離 d ≥ 1/5 − 維持証拠金率 で見送るシグナルの数
  - 建てられる件数の下限: 銘柄ごとに同時 1 つまでとし、すべての建玉が H 分後まで保有されると仮定して、
    保有中のシグナルを除いた数 (実際は損切り・ロスカットで早く終わる建玉があるので、実際の件数はこれ以上になる)
価格の扱い: シグナルの判定に必要な 1 分足の始値・高値・安値・終値を走査するだけで、建てた後の値動き・損益は見ない。
出力は件数だけ (銘柄別・期間別 (2018-01〜2019-12 / 2020-01〜2024-06)・側別)。

データ: data.binance.vision の 1 分足 (キー不要)。先物 (USDT-M) の 1 分足がある月はそれを、それより前は現物の 1 分足を使う
(固定ファイル §2、README ルール 8)。取得する月は 2024-06 まで。2024-07-01 以降の行があればエラー終了する。

実行: python3 -I src/l1_count.py <キャッシュ用ディレクトリ>
"""
import concurrent.futures as cf
import csv
import http.client
import io
import os
import pickle
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone

import numpy as np
import pandas as pd

COINS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
MMR = {"BTCUSDT": 0.0010, "ETHUSDT": 0.0017, "SOLUSDT": 0.0017}  # 固定ファイル §4 (BingX 公式、取得日 2026-12-06)
LEV = 5
BASE = dict(B=60, H=720, m=0.5)
PLATEAU = [dict(BASE, H=576), dict(BASE, H=864), dict(BASE, B=48), dict(BASE, B=72), dict(BASE, m=0.4), dict(BASE, m=0.6)]
FIRST_MONTH, LAST_MONTH = (2018, 1), (2024, 6)
SEAL = pd.Timestamp("2024-07-01", tz="UTC")
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
SPLIT = pd.Timestamp("2020-01-01", tz="UTC")
HOST = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
PREFIX = {"fut": "data/futures/um/monthly/klines/{s}/1m/", "spot": "data/spot/monthly/klines/{s}/1m/"}
NS = {"s": "http://s3.amazonaws.com/doc/2006-03-01/"}
MIN = pd.Timedelta("1min")
DAY = pd.Timedelta("1D")
PREMISE_N = 2000  # 固定ファイル §8 の検出力の目安 (n = 2,000 で t = 2.0 に必要な平均ネット約 6.7 bp)


def get(url):
    for attempt in range(5):
        try:
            return urllib.request.urlopen(url, timeout=300).read()
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def list_months(kind, sym):
    """S3 の一覧 (ファイル名だけ) から、2018-01〜2024-06 の月次ファイルがある月。"""
    prefix = PREFIX[kind].format(s=sym)
    keys, token = [], None
    while True:
        q = {"list-type": "2", "prefix": prefix}
        if token:
            q["continuation-token"] = token
        root = ET.fromstring(get(HOST + "/?" + urllib.parse.urlencode(q)))
        keys += [e.text for e in root.findall("s:Contents/s:Key", NS)]
        if root.findtext("s:IsTruncated", namespaces=NS) != "true":
            break
        token = root.findtext("s:NextContinuationToken", namespaces=NS)
    pat = re.compile(r"-1m-(\d{4})-(\d{2})\.zip$")
    ms = {(int(g.group(1)), int(g.group(2))) for k in keys if (g := pat.search(k))}
    return sorted(m for m in ms if FIRST_MONTH <= m <= LAST_MONTH)


def month_rows(kind, sym, y, m, cache):
    if (y, m) > LAST_MONTH:
        raise RuntimeError("封印ガード: 2024-07 以降の月は取得しない")
    p = os.path.join(cache, "l1", kind, sym, f"{y}-{m:02d}.npy")
    if os.path.exists(p):
        return np.load(p)
    raw = get(HOST + "/" + PREFIX[kind].format(s=sym) + f"{sym}-1m-{y}-{m:02d}.zip")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0]).decode()
    rows = [r for r in csv.reader(io.StringIO(text)) if r and r[0].isdigit()]
    a = np.array([(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in rows], dtype=float)
    if len(a) and a[:, 0].max() >= SEAL_MS:
        raise RuntimeError(f"{kind} {sym} {y}-{m:02d}: 2024-07-01 以降の行 — 封印ガード")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    np.save(p, a)
    return a


def load(cache):
    """銘柄ごとの 1 分足 (先物がある月は先物、それより前は現物) と、先物に切り替わる月。"""
    plan, info = [], {}
    for s in COINS:
        fut, spot = list_months("fut", s), list_months("spot", s)
        first_fut = fut[0] if fut else None
        use = [("spot", m) for m in spot if first_fut is None or m < first_fut] + [("fut", m) for m in fut]
        info[s] = dict(first_fut=first_fut, first_spot=spot[0] if spot else None, n_spot=sum(k == "spot" for k, _ in use),
                       n_fut=sum(k == "fut" for k, _ in use))
        plan += [(k, s, y, m) for k, (y, m) in use]
    with cf.ThreadPoolExecutor(8) as ex:
        arrs = list(ex.map(lambda j: month_rows(j[0], j[1], j[2], j[3], cache), plan))
    data = {}
    for s in COINS:
        a = np.concatenate([x for (k, s2, y, m), x in zip(plan, arrs) if s2 == s and len(x)])
        df = pd.DataFrame(a[:, 1:], columns=["o", "h", "l", "c"], index=pd.to_datetime(a[:, 0].astype("int64"), unit="ms", utc=True))
        df = df[~df.index.duplicated()].sort_index()
        if df.index.max() >= SEAL:
            raise RuntimeError("封印ガード")
        data[s] = df
    return data, info


def bars(df, B):
    """UTC 0:00 起点の B 分足。各足: 始値・高値・安値・終値と、足の開始時刻。"""
    day = df.index.floor("D")
    k = ((df.index - day) // pd.Timedelta(minutes=B)).astype(int)
    g = df.groupby([day, k])
    b = pd.DataFrame({"o": g.o.first(), "h": g.h.max(), "l": g.l.min(), "c": g.c.last()})
    b.index.names = ["day", "k"]
    b = b.reset_index()
    b["start"] = b.day + pd.to_timedelta(b.k * B, unit="min")
    return b.sort_values("start").reset_index(drop=True)


def count(df, s, p):
    """1 銘柄・1 組のパラメーターでの件数の内訳 (損益は計算しない)。"""
    B, H, m = p["B"], p["H"], p["m"]
    daily = df.groupby(df.index.floor("D")).agg(h=("h", "max"), l=("l", "min"))
    prev = daily.reindex(daily.index - DAY)
    prev.index = daily.index  # 前日 (暦の前日) の高値・安値。前日のデータがなければ NaN
    b = bars(df, B)
    b["PH"] = b.day.map(prev.h)
    b["PL"] = b.day.map(prev.l)
    b["next_open"] = b.o.shift(-1)
    b["next_start"] = b.start.shift(-1)
    b = b[b.PH.notna() & b.PL.notna()]
    out = []
    for side in ("short", "long"):
        cross = (b.h > b.PH) if side == "short" else (b.l < b.PL)
        first = b[cross].groupby("day").head(1)
        both = (first.h > first.PH) & (first.l < first.PL)
        inside = (first.c > first.PL) & (first.c < first.PH)
        for _, r in first.iterrows():
            kind = "both" if both[_] else ("signal" if inside[_] else "breakout")
            rec = dict(coin=s, side=side, day=r.day, kind=kind, entry=r.next_start)
            if kind == "signal":
                w = (r.h - r.PH) if side == "short" else (r.PL - r.l)
                stop = r.h + m * w if side == "short" else r.l - m * w
                d = abs(r.next_open - stop) / r.next_open
                rec.update(d=d, too_wide=bool(d >= 1 / LEV - MMR[s]),
                           sealed=bool(pd.isna(r.next_start) or r.next_start + pd.Timedelta(minutes=H) >= SEAL))
            out.append(rec)
    ev = pd.DataFrame(out)
    sig = ev[(ev.kind == "signal")].copy()
    sig = sig[~sig.sealed & ~sig.too_wide].sort_values("entry")
    taken, busy_until = [], None
    for i, r in sig.iterrows():
        if busy_until is None or r.entry >= busy_until:
            taken.append(i)
            busy_until = r.entry + pd.Timedelta(minutes=H)
    ev["lower_bound"] = ev.index.isin(taken)
    return ev, int((~df.index.floor("D").value_counts().reindex(daily.index).eq(1440)).sum())


def table(ev):
    rows = []
    for (coin, per, side), g in ev.groupby(["coin", "period", "side"]):
        s = g[g.kind == "signal"]
        rows.append(dict(coin=coin, period=per, side=side, first_cross=len(g), signal=len(s),
                         breakout=int((g.kind == "breakout").sum()), both=int((g.kind == "both").sum()),
                         too_wide=int(s.too_wide.sum()), sealed=int(s.sealed.sum()), lower_bound=int(g.lower_bound.sum())))
    return pd.DataFrame(rows)


def main():
    cache = sys.argv[1]
    data, info = load(cache)
    print("## データ (先物に切り替わる月 / 現物の最初の月 / 月数)")
    for s in COINS:
        i = info[s]
        print(f"- {s}: 先物の最初の月 {i['first_fut']}、現物の最初の月 {i['first_spot']}、現物の月 {i['n_spot']}、先物の月 {i['n_fut']}、"
              f"1 分足 {len(data[s]):,} 本 ({data[s].index[0]}〜{data[s].index[-1]})")
    for p in [BASE] + PLATEAU:
        evs, partial = [], {}
        for s in COINS:
            ev, partial[s] = count(data[s], s, p)
            evs.append(ev)
        ev = pd.concat(evs, ignore_index=True)
        ev["period"] = np.where(pd.to_datetime(ev.day, utc=True) < SPLIT, "2018-2019", "2020-2024/06")
        t = table(ev)
        tag = "本体" if p == BASE else "台地"
        print(f"\n## {tag} B={p['B']} 分・H={p['H']} 分・m={p['m']}")
        print("| 銘柄 | 期間 | 側 | 最初に抜けた足 | シグナル | ブレイク定着 | 両側同時 | 損切りが遠すぎて見送り | 封印にかかり見送り | 建てられる件数の下限 |")
        print("|---|---|---|---|---|---|---|---|---|---|")
        for _, r in t.iterrows():
            print(f"| {r.coin} | {r.period} | {r.side} | {r.first_cross} | {r.signal} | {r.breakout} | {r.both} | {r.too_wide} | {r.sealed} | {r.lower_bound} |")
        tot = t[["first_cross", "signal", "breakout", "both", "too_wide", "sealed", "lower_bound"]].sum()
        print(f"| 合計 | | | {tot.first_cross} | {tot.signal} | {tot.breakout} | {tot.both} | {tot.too_wide} | {tot.sealed} | {tot.lower_bound} |")
        for per in ("2018-2019", "2020-2024/06"):
            q = t[t.period == per]
            print(f"- {per}: シグナル {int(q.signal.sum())}、建てられる件数の下限 {int(q.lower_bound.sum())}")
        if p == BASE:
            print(f"- 1 分足が 1,440 本そろわない日の数 (銘柄別): {partial}")
            lb = int(tot.lower_bound)
            print(f"- 検出力の前提 (固定ファイル §8、目安 n ≥ {PREMISE_N}): 建てられる件数の下限 {lb} → "
                  + ("前提を満たす" if lb >= PREMISE_N else "**前提を下回る (検証に進まず報告)**"))


if __name__ == "__main__":
    main()
