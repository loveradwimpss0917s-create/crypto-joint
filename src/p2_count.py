"""【Claude】P2 件数確認: 日足の始値を起点にしたボラ・ブレイク (BTC) の、建てられる件数だけを数える。

固定した事前登録: prereg/P2-open-vol-breakout_2026-12-07.md (sha256 75a33cf0…3a7d)
方法: Issue #57 / PR で宣言。損益・価格・勝ち負けは計算も出力もしない。

- 取得・日足は P1 の件数確認 (src/p1_count.py、承認・実行済み) の関数をそのまま使う
  (Binance Vision の 4 時間足、現物 2018-01〜2020-01・先物 2020-01〜2024-06。FR は取得しない)。
- 封印: 2024-07 以降の月は要求しない。2024-07-01 00:00 以降の行は、値を使う前にエラー終了する (p1_count のガード)。

各日 d の判定の順 (固定ファイル §3・§9):
  (d) 前の取引の手仕舞いが d の 0:00 より後 → 判定しない
  (a) d の 0:00 の足がない → 判定しない
  (b) 前日 d−1 の 4 時間足が 6 本そろわない (日足がない場合を含む) → 判定しない
  封印: 手仕舞いの予定 (d+1 の 0:00) が 2024-07-01 00:00 以降 → 建てない
  発動: 0:00〜16:00 の足の終値が U = O + kR を上回る / L = O − kR を下回る最初の足
  (c) 建てる足 (発動した足より後の最初の足) の時刻が、手仕舞いの時刻以降 → 建てない
  手仕舞い: d+1 の 0:00 以降の最初の足の始値 (なければデータの末尾として数える)

実行: python3 -I src/p2_count.py <キャッシュ用ディレクトリ>
"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import p1_count as pc  # noqa: E402  (承認・実行済み: 取得・封印ガード・日足)

BASE_K = 0.6
PLATEAU_K = [0.48, 0.72]
DAY, SPLIT, START, SEAL = pc.DAY, pc.SPLIT, pc.START, pc.SEAL
LAST_DAY = pd.Timestamp("2024-06-30", tz="UTC")
TRIGGER_HOURS = (0, 4, 8, 12, 16)


def series_of(d):
    return "spot" if d < SPLIT else "fut"


def count(bars, k):
    """件数の辞書、建てた取引の (建てた時刻, 発動した足の時刻) の一覧、手仕舞いの時刻の一覧を返す。"""
    days = {s: pc.daily(b) for s, b in bars.items()}
    c = {"days": 0, "skip_d_prev_exit_late": 0, "skip_a_no_open_bar": 0, "skip_b_prev_day_incomplete": 0,
         "sealed": 0, "no_trigger": 0, "skip_c_entry_not_before_exit": 0, "data_end": 0, "long": 0, "short": 0}
    taken = []  # (entry_t, trig_hour, side)
    flat_at = START
    for d in pd.date_range(START, LAST_DAY, freq="D"):
        c["days"] += 1
        s = series_of(d)
        b, dd = bars[s], days[s]
        if flat_at > d:
            c["skip_d_prev_exit_late"] += 1
            continue
        if d not in b.index:
            c["skip_a_no_open_bar"] += 1
            continue
        prev = d - DAY
        if prev not in dd.index or dd.loc[prev, "nbars"] < 6:
            c["skip_b_prev_day_incomplete"] += 1
            continue
        if d + DAY >= SEAL:
            c["sealed"] += 1
            continue
        o = b.loc[d, "o"]
        r = dd.loc[prev, "h"] - dd.loc[prev, "l"]
        up, lo = o + k * r, o - k * r
        win = b[(b.index >= d) & (b.index < d + DAY) & b.index.hour.isin(TRIGGER_HOURS)]
        side, trig_t = None, None
        for t, row in win.iterrows():
            if row["c"] > up:
                side, trig_t = "long", t
                break
            if row["c"] < lo:
                side, trig_t = "short", t
                break
        if side is None:
            c["no_trigger"] += 1
            continue
        after = b.index[b.index > trig_t]
        exits = b.index[b.index >= d + DAY]
        if len(after) == 0 or len(exits) == 0:
            c["data_end"] += 1
            continue
        t_e, t_x = after[0], exits[0]
        if t_e >= t_x:
            c["skip_c_entry_not_before_exit"] += 1
            continue
        c[side] += 1
        taken.append((t_e, trig_t.hour, side))
        flat_at = t_x
    c["taken"] = c["long"] + c["short"]
    return c, taken


def breakdown(taken):
    ti = pd.DatetimeIndex([t for t, _, _ in taken])
    by_year = pd.Series(1, index=ti).groupby(ti.year).sum().to_dict() if len(ti) else {}
    by_period = {"2018-2019": int((ti < SPLIT).sum()), "2020-2024/06": int((ti >= SPLIT).sum())}
    by_hour = pd.Series([h for _, h, _ in taken]).value_counts().sort_index().to_dict() if taken else {}
    per_month = len(taken) / 78
    return by_year, by_period, by_hour, per_month


def main():
    bars = pc.load(sys.argv[1])
    print("data:", pc.gaps(bars))
    print("premise: taken (k=0.6) >= 600")
    for k in [BASE_K] + PLATEAU_K:
        c, taken = count(bars, k)
        by_year, by_period, by_hour, per_month = breakdown(taken)
        tag = "BASE" if k == BASE_K else "plateau"
        print(f"[{tag}] k={k}: {c}")
        print(f"    per_month={per_month:.2f} by_period={by_period} by_trigger_hour={by_hour} by_year={by_year}")
    c, _ = count(bars, BASE_K)
    print("premise met" if c["taken"] >= 600 else "premise NOT met -> 検出不能 (件数の制約)")


if __name__ == "__main__":
    main()
