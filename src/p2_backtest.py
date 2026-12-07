"""【Claude】P2 バックテスト: 日足の始値を起点にしたボラ・ブレイク (BTC、翌日 0:00 決済、名目 1 倍)。

固定した事前登録: prereg/P2-open-vol-breakout_2026-12-07.md (sha256 75a33cf0…3a7d)
実装上の解釈   : prereg/P2-implementation-notes_2026-12-07.md
件数確認       : results/T-028-P2-count-result.md (src/p2_count.py、blob f2746df)
パラメーターの変更・追加探索はしない。実行は本体 (k = 0.6) と台地 2 通り (0.48 / 0.72) の 1 回だけ。

損益・口座・月次・DD の計算は P1 の承認済みスクリプト (src/p1_backtest.py、blob d728f28) の関数を使う。
封印: 4 時間足・FR とも 2024-06 までの月だけ (p1_count / p1_backtest のガード)。

実行: python3 -I src/p2_backtest.py <キャッシュ用ディレクトリ>
"""
import math
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import p1_backtest as pb  # noqa: E402  (承認・実行済み: FR・損益・口座・月次・DD)
import p1_count as pc  # noqa: E402  (承認・実行済み: 取得・日足)
import p2_count as qc  # noqa: E402  (承認・実行済み: P2 の判定と件数)

BASE_K, PLATEAU_K = qc.BASE_K, qc.PLATEAU_K
DAY, SPLIT, START, SEAL = pc.DAY, pc.SPLIT, pc.START, pc.SEAL


# ---------------------------------------------------------------- 取引 (p2_count.count と同じ判定で、記録を残す)
def trades(bars, k):
    days = {s: pc.daily(b) for s, b in bars.items()}
    c = {"days": 0, "skip_d_prev_exit_late": 0, "skip_a_no_open_bar": 0, "skip_b_prev_day_incomplete": 0,
         "sealed": 0, "no_trigger": 0, "skip_c_entry_not_before_exit": 0, "data_end": 0, "long": 0, "short": 0}
    rec = []
    flat_at = START
    for d in pd.date_range(START, qc.LAST_DAY, freq="D"):
        c["days"] += 1
        s = qc.series_of(d)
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
        win = b[(b.index >= d) & (b.index < d + DAY) & b.index.hour.isin(qc.TRIGGER_HOURS)]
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
        rec.append(dict(day=d, series=s, o=o, r=r, up=up, lo=lo, side=side, sgn=1 if side == "long" else -1,
                        trig_t=trig_t, trig_hour=trig_t.hour, entry_t=t_e, entry_px=b.loc[t_e, "o"],
                        exit_t=t_x, exit_px=b.loc[t_x, "o"], kind="time"))
        flat_at = t_x
    c["taken"] = c["long"] + c["short"]
    cols = ["day", "series", "o", "r", "up", "lo", "side", "sgn", "trig_t", "trig_hour", "entry_t", "entry_px",
            "exit_t", "exit_px", "kind"]
    return c, pd.DataFrame(rec, columns=cols)


def line(tag, k, s):
    return (f"| {tag} | {k} | {s['n']} | {s['mean']:+.2f} | {s['t']:.2f} | {s['win']:.1f}% | {s['pmc']:+.2f} | "
            f"{s['splits_pos']}/5 (" + " / ".join(f"{v:+.1f}" for v in s["splits"]) + f") | {s['pf']:.2f} | {s['total']:+.1f}% | "
            f"{s['mdd']:.1f}% | {s['worst_day']:+.2f}% ({s['worst_day_at']}) | {s['mmean']:+.2f}% (SE {s['mse']:.2f}) | "
            f"{s['med']:+.2f}% | {pb.fmt_cap(s['cap_mean'])} |")


def p1_overlap(t):
    """P1 (本体、results/P1-trades-N7-H5.csv) と、建玉の期間が重なる P2 の取引の割合。"""
    p1 = pd.read_csv("results/P1-trades-N7-H5.csv", parse_dates=["entry_t", "exit_t"])
    a = p1.entry_t.values.astype("datetime64[ns]")
    b = p1.exit_t.values.astype("datetime64[ns]")
    hit = 0
    for _, x in t.iterrows():
        e, f = np.datetime64(x.entry_t.tz_localize(None), "ns"), np.datetime64(x.exit_t.tz_localize(None), "ns")
        if ((a < f) & (b > e)).any():
            hit += 1
    return hit / len(t) if len(t) else float("nan")


def main():
    cache = sys.argv[1]
    bars = pc.load(cache)
    res = {}
    for k in [BASE_K] + PLATEAU_K:  # 損益の計算・FR の取得の前に、件数確認 (承認・実行済み) と同じ判定であることを確かめる
        c_ref, _ = qc.count(bars, k)
        c, t = trades(bars, k)
        assert c == c_ref, f"件数確認と一致しない: {k} {c} {c_ref}"
        res[k] = (c, t)
    fr = pb.load_fr(cache)
    out = {}
    for k, (c, t) in res.items():
        t = pb.pnl(t, fr)
        t, eq = pb.account(t, bars)  # 手仕舞い > 建て・建玉の重なりなしを assert
        out[k] = (c, t, eq)

    summ = {k: pb.summary(t, eq) for k, (c, t, eq) in out.items()}
    print("## 主要な項目 (トレードごとの bp は名目に対する値。月次・DD は日次の評価額。名目は評価額の 1 倍)")
    print("| 区分 | k | 件数 | 平均ネット (bp) | t | 勝率 | 価格 − コスト (bp) | 5 分割 | PF | 合計 | MaxDD | 最悪日 | 月次平均 | 月次中央値 | 月 5 万円の原資 (月次平均) |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for k in out:
        print(line("本体" if k == BASE_K else "台地", k, summ[k]))
    s = summ[BASE_K]
    c, t, eq = out[BASE_K]
    plat = [summ[k]["mean"] for k in PLATEAU_K]
    ok = [s["n"] >= 30, s["mean"] > 0 and s["t"] >= 2.0, s["pmc"] > 0, s["splits_pos"] >= 3, all(v > 0 for v in plat)]
    print("\n## 生存バー (固定ファイル §7)")
    print(f"1. n ≥ 30: {s['n']} → {'○' if ok[0] else '×'}")
    print(f"2. 平均ネット > 0 かつ t ≥ 2.0: {s['mean']:+.2f} bp、t {s['t']:.2f} → {'○' if ok[1] else '×'}")
    print(f"3. 価格 − コスト > 0: {s['pmc']:+.2f} bp → {'○' if ok[2] else '×'}")
    print(f"4. 5 分割のうち 3/5 以上がプラス: {s['splits_pos']}/5 → {'○' if ok[3] else '×'}")
    print("5. 台地 2 通り (k 0.48 / 0.72) の両方で平均ネット > 0: " + " / ".join(f"{v:+.2f}" for v in plat) + f" → {'○' if ok[4] else '×'}")
    print(f"判定: {'生存バー通過' if all(ok) else '不合格'} ({sum(ok)}/5)")
    g1 = s["mmean"] - s["mse"] >= pb.B103_MONTHLY * 100
    g2 = s["mdd"] >= pb.MDD_LIMIT * 100
    print("\n## 前進ペーパーへの条件 (kinoko 2026-12-07、固定 §7)")
    print(f"- 月次平均 − 標準誤差 ≥ +2.16%: {s['mmean']:+.2f}% − {s['mse']:.2f}% = {s['mmean'] - s['mse']:+.2f}% → {'○' if g1 else '×'}")
    print(f"- MaxDD ≥ −30%: {s['mdd']:.1f}% → {'○' if g2 else '×'}")
    print(f"- 前進ペーパーの条件: {'満たす' if all(ok) and g1 and g2 else '満たさない'}")

    print("\n## 本体の詳細")
    print(f"- 分解 (bp/件): 価格 {s['price']:+.2f} / FR {s['fr']:+.2f} / コスト {s['cost']:.2f}")
    nofr = t.price - t.cost
    q = pb.tstats(nofr)
    print(f"- 参考: FR を含めないネット (価格 − コスト) {q['mean']:+.2f} bp、t {q['t']:.2f} (合否は FR を含めた値で判定)")
    print(f"- 勝率 {s['win']:.1f}%、平均の勝ち {s['avg_win']:+.1f} bp、平均の負け {s['avg_loss']:+.1f} bp、PF {s['pf']:.2f}")
    print(f"- 最悪のトレード {s['worst_trade']:+.1f} bp (建て {s['worst_trade_at']})、最悪日 {s['worst_day']:+.2f}% ({s['worst_day_at']})")
    im, nm = pb.idle_months(t, eq)
    print(f"- 月次 ({s['months']} か月): 平均 {s['mmean']:+.2f}% (標準誤差 {s['mse']:.2f}%)、中央値 {s['med']:+.2f}%、最悪 {s['mworst']:+.2f}%、"
          f"建玉のない月 {im} / {nm}、月あたりの件数 {len(t) / nm:.2f}")
    print(f"- 月 5 万円に必要な原資: 月次平均で {pb.fmt_cap(s['cap_mean'])}、月次中央値で {pb.fmt_cap(s['cap_med'])} (B1-03 約 231 万円)")
    hold = (t.exit_t - t.entry_t).dt.total_seconds() / 3600
    print(f"- 保有時間: 平均 {hold.mean():.1f} 時間、中央値 {hold.median():.1f} 時間。全期間に対する保有の比率 "
          f"{hold.sum() / ((SEAL - START).total_seconds() / 3600) * 100:.1f}%")
    print(f"- 件数の内訳: {c}")
    sd = pb.short_days(bars)
    ts = t[[bool(set(pd.date_range(x.day - DAY, x.exit_t.floor('D'), freq='D')) & sd[x.series]) for _, x in t.iterrows()]]
    print(f"- 4 時間足が 6 本そろわない日に関わる取引 (前日〜手仕舞いの日): {len(ts)} 件、平均ネット "
          f"{(ts.net.mean() * 1e4 if len(ts) else float('nan')):+.1f} bp")
    print("\n## 内訳 (bp/件)")
    for col in ("side", "trig_hour", "series"):
        for kk, g in t.groupby(col):
            q = pb.tstats(g.net)
            print(f"- {col}={kk}: 件数 {q['n']}、平均ネット {q['mean']:+.2f}、t {q['t']:.2f}、勝率 {q['win']:.1f}%、"
                  f"価格 − コスト {(g.price - g.cost).mean() * 1e4:+.2f}")
    print("\n## 期間を分けた成績 (README ルール 8)")
    for name, g, e in (("2018-01〜2019-12 (現物代用)", t[t.entry_t < SPLIT], eq[eq.index <= SPLIT]),
                       ("2020-01〜2024-06 (先物)", t[t.entry_t >= SPLIT], eq[eq.index >= SPLIT])):
        q = pb.tstats(g.net)
        e = e / e.iloc[0] * pb.E0
        mr = pb.monthly(e, pb.E0)
        print(f"- {name}: 件数 {q['n']}、平均ネット {q['mean']:+.2f} bp、t {q['t']:.2f}、価格 − コスト {(g.price - g.cost).mean() * 1e4:+.2f} bp、"
              f"MaxDD {pb.mdd(e) * 100:.1f}%、月次平均 {mr.mean() * 100:+.2f}%、月次中央値 {mr.median() * 100:+.2f}%")
    print("\n## 年別")
    for y, g in t.groupby(t.entry_t.dt.year):
        print(f"- {y}: 件数 {len(g)}、平均ネット {g.net.mean() * 1e4:+.2f} bp")

    tues = pd.date_range("2018-01-02", "2024-06-25", freq="W-TUE", tz="UTC")
    pw = pb.weekly_from_daily(eq, tues)
    bb = pd.read_csv("data/batch1_returns.csv")
    bb = bb[bb.strategy == "B1-03"]
    bb = pd.Series(bb.net_return.values, index=pd.to_datetime(bb.date, utc=True))
    j = pd.concat({"P2": pw, "B1": bb}, axis=1, join="inner").dropna()
    print("\n## 重なり")
    print(f"- B1-03 (週次、共通 {len(j)} 週): 相関 {j.P2.corr(j.B1):.3f}; MaxDD P2 {pb.mdd((1 + j.P2).cumprod()) * 100:.2f}% / "
          f"B1-03 {pb.mdd((1 + j.B1).cumprod()) * 100:.2f}% / 50/50 {pb.mdd((1 + 0.5 * j.P2 + 0.5 * j.B1).cumprod()) * 100:.2f}%")
    e = pd.read_csv("data/f1_equity_BTCUSDT.csv", parse_dates=["date"]).set_index("date").equity.sort_index()
    f = e / e.shift(1).fillna(100_000.0) - 1
    f.index = f.index.tz_localize("UTC")
    fw = pd.Series({w: (1 + f[(f.index >= w) & (f.index < w + 7 * DAY)]).prod() - 1 for w in pw.index if w >= f.index[0]})
    j = pd.concat({"P2": pw, "F1": fw}, axis=1, join="inner").dropna()
    print(f"- F1 BTC (週次、共通 {len(j)} 週): 相関 {j.P2.corr(j.F1):.3f}; MaxDD P2 {pb.mdd((1 + j.P2).cumprod()) * 100:.2f}% / "
          f"F1 {pb.mdd((1 + j.F1).cumprod()) * 100:.2f}% / 50/50 {pb.mdd((1 + 0.5 * j.P2 + 0.5 * j.F1).cumprod()) * 100:.2f}%")
    p1e = pd.read_csv("results/P1-equity-N7-H5.csv", index_col=0, parse_dates=True).equity
    p1e.index = pd.to_datetime(p1e.index, utc=True)
    jd = pd.concat({"P2": eq.pct_change(), "P1": p1e.pct_change()}, axis=1, join="inner").dropna()
    print(f"- P1 (本体): 建玉の期間が P1 と重なる P2 の取引 {p1_overlap(t) * 100:.1f}%、日次リターンの相関 {jd.P2.corr(jd.P1):.3f} (共通 {len(jd)} 日)")

    print("\n## Pine Script との突き合わせ用: 本体の最後の 20 件")
    cols = ["day", "side", "o", "r", "up", "lo", "trig_t", "entry_t", "entry_px", "exit_t", "exit_px"]
    print(t[cols].tail(20).to_string(index=False))

    for k, (c, t, eq) in out.items():
        tag = f"k{k}"
        t.to_csv(f"results/P2-trades-{tag}.csv", index=False)
        eq.to_csv(f"results/P2-equity-{tag}.csv", header=["equity"])


if __name__ == "__main__":
    main()
