"""【Claude】P1 件数確認: 日足 NR7 収縮 → 4 時間足の終値で発動するブレイク追随 (BTC) の、建てられる件数だけを数える。

固定した事前登録: prereg/P1-nr7-breakout_2026-12-07.md (sha256 73ab4676…f434)
方法の宣言: Issue #57 (T-028)。損益・価格・手仕舞いの理由・勝ち負けは計算も出力もしない。

- 手仕舞いの時刻は「保有中で無視」を数えるためだけに内部で決める (損切り = 4 時間足の終値が反対側を越えた次の足の始値、
  または建ててから H×24 時間後の足の始値の早い方)。参考として、損切りを使わず全件 H 日保有とみなした件数 (下限) も出す。
- 取得: Binance Vision の 4 時間足 (現物 2018-01〜2020-01、先物 2020-01〜2024-06)。FR は取得しない。
  現物の 2020-01 は、2019-12 に建てた現物の建玉の手仕舞いの時刻を決めるためだけに使う (2020 年の日は先物の系列で判定する)。
- 封印: 2024-07 以降の月は要求しない。2024-07-01 00:00 以降の行を受け取ったら、値を使う前にエラー終了する。

実行: python3 -I src/p1_count.py <キャッシュ用ディレクトリ>
"""
import csv
import io
import os
import pickle
import sys
import urllib.error
import zipfile
from datetime import datetime, timezone

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from x1_backtest import get  # noqa: E402  (承認済み: 再試行つきの取得)

BASE = (7, 5)  # (N, H)
PLATEAU = [(5, 5), (9, 5), (7, 4), (7, 6)]
SPLIT = pd.Timestamp("2020-01-01", tz="UTC")
START = pd.Timestamp("2018-01-01", tz="UTC")
SEAL = pd.Timestamp("2024-07-01", tz="UTC")
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
HOST = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
URLS = {
    "spot": HOST + "/data/spot/monthly/klines/BTCUSDT/4h/BTCUSDT-4h-{y}-{m:02d}.zip",
    "fut": HOST + "/data/futures/um/monthly/klines/BTCUSDT/4h/BTCUSDT-4h-{y}-{m:02d}.zip",
}
# 先物の月次 4 時間足は 2020-01 から (2019-09 は 404。固定ファイル §2 の「2019-09 以降は先物の日足がある」は誤り)。
# そのため 2020-01 の最初の N−1 日は先物の直近 N 日がそろわず、収縮日の判定をしない (現物で補わない)。
RANGES = {"spot": ((2018, 1), (2020, 1)), "fut": ((2020, 1), (2024, 6))}
DAY = pd.Timedelta("1D")
BAR = pd.Timedelta("4h")


# ---------------------------------------------------------------- 取得
def months(first, last):
    y, m = first
    while (y, m) <= last:
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def parse(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0]).decode()
    rows = [r for r in csv.reader(io.StringIO(text)) if r and r[0].isdigit()]
    for r in rows:  # 封印ガード: 値を使う前に確かめる
        if int(r[0]) >= SEAL_MS:
            raise RuntimeError("2024-07-01 以降の行 — 封印ガード")
    return [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in rows]


def month_rows(kind, y, m, cache):
    assert (y, m) <= (2024, 6)
    p = os.path.join(cache, "p1", kind, f"{y}-{m:02d}.pkl")
    if os.path.exists(p):
        with open(p, "rb") as f:
            return pickle.load(f)
    try:
        rows = parse(get(URLS[kind].format(y=y, m=m)))
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{kind} {y}-{m:02d}: HTTP {e.code}") from e
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        pickle.dump(rows, f)
    return rows


def bars_from_rows(rows):
    """4 時間足の DataFrame (index = 足の開始時刻 UTC、列 o/h/l/c)。"""
    df = pd.DataFrame(rows, columns=["t", "o", "h", "l", "c"]).drop_duplicates("t").sort_values("t")
    df.index = pd.to_datetime(df.pop("t"), unit="ms", utc=True).dt.as_unit("ns")
    if (df.index >= SEAL).any():
        raise RuntimeError("封印ガード")
    return df


def load(cache):
    return {k: bars_from_rows([r for y, m in months(*RANGES[k]) for r in month_rows(k, y, m, cache)])
            for k in RANGES}


# ---------------------------------------------------------------- 判定
def daily(bars):
    """UTC 日足 (高値の最大・安値の最小) と、その日の 4 時間足の本数。"""
    g = bars.groupby(bars.index.floor("D"))
    return pd.DataFrame({"h": g["h"].max(), "l": g["l"].min(), "nbars": g.size()})


def setups(day, n):
    """収縮日: 値幅が直近 n 日 (当日を含む、存在する日足 n 本) の最小と等しい日。最初の n−1 日は判定しない。"""
    r = day["h"] - day["l"]
    is_nr = r <= r.rolling(n, min_periods=n).min()
    return day[is_nr.fillna(False).astype(bool)]


def count(bars, n, h, use_stop=True):
    """bars = {"spot": df, "fut": df}。件数の辞書と、建てた件数の年別・期間別を返す。"""
    days = {k: daily(v) for k, v in bars.items()}
    cand = []  # (収縮日 d, 系列)
    for k, sel in (("spot", lambda d: (d >= START) & (d < SPLIT)), ("fut", lambda d: (d >= SPLIT))):
        s = setups(days[k], n)
        s = s[sel(s.index)]
        cand += [(d, k) for d in s.index]
    cand.sort()
    c = {"setup": len(cand), "busy": 0, "no_trigger": 0, "sealed": 0, "data_end": 0,
         "long": 0, "short": 0}
    taken = []
    flat_at = START  # 現在の建玉が手仕舞う時刻 (この時刻以降は建玉なし)
    for d, k in cand:
        b = bars[k]
        day_d = days[k].loc[d]
        hs, ls = day_d["h"], day_d["l"]
        d1 = d + DAY
        if flat_at > d1:  # d+1 の 0:00 に建玉を持っている
            c["busy"] += 1
            continue
        win = b[(b.index >= d1) & (b.index < d1 + DAY)]
        side, trig_t = None, None
        for t, row in win.iterrows():
            if row["c"] > hs:
                side, trig_t = "long", t
                break
            if row["c"] < ls:
                side, trig_t = "short", t
                break
        if side is None:
            c["no_trigger"] += 1
            continue
        after = b[b.index > trig_t]
        if after.empty:
            c["data_end"] += 1
            continue
        t_e = after.index[0]
        t_time = t_e + h * DAY
        if t_time >= SEAL:
            c["sealed"] += 1
            continue
        held = b[b.index >= t_e]
        time_bars = held[held.index >= t_time]
        if time_bars.empty:
            c["data_end"] += 1
            continue
        t_exit = time_bars.index[0]
        if use_stop:
            path = held[held.index < t_exit]
            hit = path["c"] < ls if side == "long" else path["c"] > hs
            if hit.any():
                t_hit = hit.idxmax()
                nxt = held.index[held.index > t_hit]
                t_exit = min(t_exit, nxt[0])
        c[side] += 1
        taken.append(t_e)
        flat_at = t_exit
    c["taken"] = c["long"] + c["short"]
    ti = pd.DatetimeIndex(taken)
    by_year = pd.Series(1, index=ti).groupby(ti.year).sum().to_dict() if len(ti) else {}
    by_period = {"2018-2019": int((ti < SPLIT).sum()), "2020-2024/06": int((ti >= SPLIT).sum())}
    return c, by_year, by_period


def gaps(bars):
    out = {}
    for k, b in bars.items():
        dd = daily(b)
        out[k] = {"bars": len(b), "days": len(dd), "days_lt6": int((dd["nbars"] < 6).sum()),
                  "first": str(b.index[0]), "last": str(b.index[-1])}
    return out


def main():
    cache = sys.argv[1]
    bars = load(cache)
    print("data:", gaps(bars))
    print("premise: taken (N7,H5, with stop) >= 160")
    for n, h in [BASE] + PLATEAU:
        c, by_year, by_period = count(bars, n, h, use_stop=True)
        lb, _, _ = count(bars, n, h, use_stop=False)
        tag = "BASE" if (n, h) == BASE else "plateau"
        print(f"[{tag}] N={n} H={h}: {c} | lower_bound_taken(no stop)={lb['taken']}")
        print(f"    by_period={by_period} by_year={by_year}")
    c, _, _ = count(bars, *BASE)
    print("premise met" if c["taken"] >= 160 else "premise NOT met -> 検出不能 (件数の制約)")


if __name__ == "__main__":
    main()
