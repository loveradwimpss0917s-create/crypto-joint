"""【Claude】P1 バックテスト: 日足 NR7 収縮 → 4 時間足の終値で発動するブレイク追随 (BTC、名目 1 倍)。

固定した事前登録: prereg/P1-nr7-breakout_2026-12-07.md (sha256 73ab4676…f434)
実装上の解釈   : prereg/P1-implementation-notes_2026-12-07.md
件数確認       : results/T-028-P1-count-result.md (src/p1_count.py、blob 8decb1a)
パラメーターの変更・追加探索はしない。実行は本体 (N7・H5) と台地 4 通りの 1 回だけ。

封印: 4 時間足・FR とも 2024-06 までの月だけを取得し、2024-07-01 以降の行は値を使う前にエラー終了する。

実行: python3 -I src/p1_backtest.py <キャッシュ用ディレクトリ>
"""
import csv
import io
import math
import os
import sys
import urllib.error
import zipfile

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import p1_count as pc  # noqa: E402  (承認済み・実行済み: 取得・日足・収縮日・件数)

BASE, PLATEAU = pc.BASE, pc.PLATEAU
COST = 0.0008  # 片道 (taker 0.05% + スリッページ 0.03%、majors)
E0 = 1.0
B103_MONTHLY = 0.0216
MDD_LIMIT = -0.30
TARGET_JPY = 50_000
DAY, SPLIT, START, SEAL = pc.DAY, pc.SPLIT, pc.START, pc.SEAL
FR_URL = pc.HOST + "/data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-{y}-{m:02d}.zip"


# ---------------------------------------------------------------- FR
def load_fr(cache):
    out = []
    for y, m in pc.months((2020, 1), (2024, 6)):
        p = os.path.join(cache, "p1", "fr", f"{y}-{m:02d}.npy")
        if os.path.exists(p):
            a = np.load(p)
        else:
            try:
                raw = pc.get(FR_URL.format(y=y, m=m))
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                a = np.zeros((0, 2))
            else:
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    text = z.read(z.namelist()[0]).decode()
                r = [x for x in csv.reader(io.StringIO(text)) if x and x[0].isdigit()]
                a = np.array([(int(x[0]), float(x[-1])) for x in r], dtype=float).reshape(-1, 2)
                if len(a) and a[:, 0].max() >= pc.SEAL_MS:  # 値を使う前に確かめる
                    raise RuntimeError("FR: 2024-07-01 以降の行 — 封印ガード")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            np.save(p, a)
        out.append(a)
    a = np.concatenate(out)
    t = pd.to_datetime(a[:, 0].astype("int64"), unit="ms", utc=True).floor("min").as_unit("ns")
    return pd.Series(a[:, 1], index=t).sort_index()


# ---------------------------------------------------------------- 取引 (p1_count.count と同じ判定で、記録を残す)
def trades(bars, n, h):
    days = {k: pc.daily(v) for k, v in bars.items()}
    cand = []
    for k, sel in (("spot", lambda d: (d >= START) & (d < SPLIT)), ("fut", lambda d: (d >= SPLIT))):
        s = pc.setups(days[k], n)
        cand += [(d, k) for d in s[sel(s.index)].index]
    cand.sort()
    c = {"setup": len(cand), "busy": 0, "no_trigger": 0, "sealed": 0, "data_end": 0, "long": 0, "short": 0}
    rec = []
    flat_at = START
    for d, k in cand:
        b = bars[k]
        hs, ls = days[k].loc[d, "h"], days[k].loc[d, "l"]
        d1 = d + DAY
        if flat_at > d1:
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
        t_exit, kind = time_bars.index[0], "time"
        path = held[held.index < t_exit]
        hit = path["c"] < ls if side == "long" else path["c"] > hs
        if hit.any():
            nxt = held.index[held.index > hit.idxmax()][0]
            if nxt < t_exit:
                t_exit, kind = nxt, "stop"
        c[side] += 1
        rec.append(dict(setup_d=d, series=k, hs=hs, ls=ls, side=side, sgn=1 if side == "long" else -1,
                        trig_t=trig_t, entry_t=t_e, entry_px=b.loc[t_e, "o"], exit_t=t_exit, exit_px=b.loc[t_exit, "o"],
                        kind=kind))
        flat_at = t_exit
    c["taken"] = c["long"] + c["short"]
    cols = ["setup_d", "series", "hs", "ls", "side", "sgn", "trig_t", "entry_t", "entry_px", "exit_t", "exit_px", "kind"]
    return c, pd.DataFrame(rec, columns=cols)


def pnl(t, fr):
    t = t.copy()
    r = t.exit_px / t.entry_px
    t["price"] = t.sgn * (r - 1)
    t["cost"] = COST * (1 + r)  # 建て: 名目 × COST、手仕舞い: 名目 × (手仕舞い価格 / 建値) × COST
    frs = []
    for _, x in t.iterrows():
        if x.series != "fut":
            frs.append(0.0)  # 現物代用の期間は 0
            continue
        s = fr[(fr.index > x.entry_t) & (fr.index <= x.exit_t)].sum()
        frs.append(-x.sgn * s)  # ロングは正の FR を支払い、ショートは受け取る
    t["fr"] = frs
    t["net"] = t.price + t.fr - t.cost
    return t


# ---------------------------------------------------------------- 口座 (名目 = 評価額の 1 倍、建玉は 1 つ)
def account(t, bars):
    """日次の評価額 (各日 UTC 0:00)。手仕舞いの時刻 ≤ T の取引は確定済み。建てた時刻 < T < 手仕舞いの時刻 の建玉は、
    T より前の最後の 4 時間足の終値で含み損益を評価する (建ての片道コストは差し引く、未決済の FR は含めない)。
    建てた時刻 = T の建玉は、T ではまだ評価に入れない。"""
    t = t.sort_values("entry_t").reset_index(drop=True)
    assert (t.exit_t > t.entry_t).all(), "手仕舞いが建てと同じ足以前"
    assert (t.entry_t.iloc[1:].values >= t.exit_t.iloc[:-1].values).all(), "建玉が重なっている"
    e_in, e = [], E0
    for _, x in t.iterrows():
        e_in.append(e)
        e = e * (1 + x.net)
    t["E_in"] = e_in
    t["E_out"] = t.E_in * (1 + t.net)
    idx = pd.date_range(START + DAY, SEAL, freq="D")
    vals = []
    j = 0
    for T in idx:
        while j < len(t) and t.exit_t.iloc[j] <= T:
            j += 1
        realized = t.E_out.iloc[j - 1] if j > 0 else E0
        v = realized
        if j < len(t) and t.entry_t.iloc[j] < T:
            x = t.iloc[j]
            b = bars[x.series]
            px = b.loc[b.index < T, "c"].iloc[-1]
            v = x.E_in * (1 + x.sgn * (px / x.entry_px - 1) - COST)
        vals.append(v)
    return t, pd.Series(vals, index=idx)


def mdd(e):
    e = pd.concat([pd.Series([e.iloc[0] if len(e) else E0]), e.reset_index(drop=True)])
    return float((e / e.cummax() - 1).min())


def monthly(eq, base):
    e = eq.copy()
    e.index = e.index - DAY  # 索引 T は T の 0:00 (= 前日の終わり) の値。前日の日付に付け替えてから暦の月末をとる (T-021 判定の標準)
    m = e.resample("ME").last()
    m = pd.concat([pd.Series([base], index=[m.index[0] - pd.offsets.MonthEnd(1)]), m])
    return m.pct_change().dropna()


def tstats(x):
    n = len(x)
    if n < 2:
        return dict(n=n, mean=float("nan"), t=float("nan"), win=float("nan"))
    return dict(n=n, mean=x.mean() * 1e4, t=x.mean() / x.std(ddof=1) * math.sqrt(n), win=(x > 0).mean() * 100)


def idle_months(t, eq):
    """建玉を一度も持たなかった暦の月の数。"""
    months = pd.period_range(eq.index[0] - DAY, eq.index[-1] - DAY, freq="M")
    busy = set()
    for _, x in t.iterrows():
        busy |= set(pd.period_range(x.entry_t.tz_localize(None), (x.exit_t - pd.Timedelta("1ns")).tz_localize(None), freq="M"))
    return sum(m not in busy for m in months), len(months)


def summary(t, eq):
    x = t.net
    s = tstats(x)
    sp = np.array_split(x.values, 5)
    dr = eq.pct_change().dropna()
    mr = monthly(eq, E0)
    win, loss = x[x > 0], x[x <= 0]
    mmean, se = float(mr.mean()), float(mr.std(ddof=1) / math.sqrt(len(mr)))
    s.update(pmc=(t.price - t.cost).mean() * 1e4, price=t.price.mean() * 1e4, fr=t.fr.mean() * 1e4, cost=t.cost.mean() * 1e4,
             splits=[v.mean() * 1e4 for v in sp], splits_pos=int(sum(v.mean() > 0 for v in sp)),
             avg_win=win.mean() * 1e4 if len(win) else float("nan"), avg_loss=loss.mean() * 1e4 if len(loss) else float("nan"),
             pf=win.sum() / -loss.sum() if loss.sum() < 0 else float("inf"),
             total=(eq.iloc[-1] / E0 - 1) * 100, mdd=mdd(eq) * 100, worst_day=dr.min() * 100, worst_day_at=dr.idxmin().date(),
             worst_trade=x.min() * 1e4, worst_trade_at=t.entry_t[x.idxmin()], mmean=mmean * 100, mse=se * 100,
             med=float(mr.median()) * 100, mworst=mr.min() * 100, months=len(mr),
             cap_mean=(TARGET_JPY / mmean / 1e4) if mmean > 0 else float("nan"),
             cap_med=(TARGET_JPY / mr.median() / 1e4) if mr.median() > 0 else float("nan"))
    return s


def fmt_cap(v):
    return f"約 {v:,.0f} 万円" if v == v else "算出不能"


def line(tag, nh, s):
    return (f"| {tag} | {nh[0]} | {nh[1]} | {s['n']} | {s['mean']:+.2f} | {s['t']:.2f} | {s['win']:.1f}% | {s['pmc']:+.2f} | "
            f"{s['splits_pos']}/5 (" + " / ".join(f"{v:+.1f}" for v in s["splits"]) + f") | {s['pf']:.2f} | {s['total']:+.1f}% | "
            f"{s['mdd']:.1f}% | {s['worst_day']:+.2f}% ({s['worst_day_at']}) | {s['mmean']:+.2f}% (SE {s['mse']:.2f}) | "
            f"{s['med']:+.2f}% | {fmt_cap(s['cap_mean'])} |")


def weekly_from_daily(eq, tuesdays):
    out = {}
    for w in tuesdays:
        a, b = eq.index.searchsorted(w), eq.index.searchsorted(w + 7 * DAY)
        if a < len(eq) and b < len(eq) and eq.index[a] == w and eq.index[b] == w + 7 * DAY:
            out[w] = eq.iloc[b] / eq.iloc[a] - 1
    return pd.Series(out)


def short_days(bars):
    return {k: set(pc.daily(v).query("nbars < 6").index) for k, v in bars.items()}


def touches_short_day(x, sd):
    days = set(pd.date_range(x.setup_d, x.exit_t.floor("D"), freq="D"))
    return bool(days & sd[x.series])


def main():
    cache = sys.argv[1]
    bars = pc.load(cache)
    res = {}
    for nh in [BASE] + PLATEAU:  # 損益の計算・FR の取得の前に、件数確認 (承認・実行済み) と同じ判定であることを確かめる
        c_ref, _, _ = pc.count(bars, *nh, use_stop=True)
        c, t = trades(bars, *nh)
        assert c == c_ref, f"件数確認と一致しない: {nh} {c} {c_ref}"
        res[nh] = (c, t)
    fr = load_fr(cache)
    out = {}
    for nh, (c, t) in res.items():
        t = pnl(t, fr)
        t, eq = account(t, bars)
        out[nh] = (c, t, eq)

    print("## 主要な項目 (トレードごとの bp は名目に対する値。月次・DD は日次の評価額。名目は評価額の 1 倍)")
    print("| 区分 | N | H | 件数 | 平均ネット (bp) | t | 勝率 | 価格 − コスト (bp) | 5 分割 | PF | 合計 | MaxDD | 最悪日 | 月次平均 | 月次中央値 | 月 5 万円の原資 (月次平均) |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    summ = {nh: summary(t, eq) for nh, (c, t, eq) in out.items()}
    for nh in out:
        print(line("本体" if nh == BASE else "台地", nh, summ[nh]))
    s = summ[BASE]
    c, t, eq = out[BASE]
    plat = [summ[nh]["mean"] for nh in PLATEAU]
    ok = [s["n"] >= 30, s["mean"] > 0 and s["t"] >= 2.0, s["pmc"] > 0, s["splits_pos"] >= 3, all(v > 0 for v in plat)]
    print("\n## 生存バー (固定ファイル §7)")
    print(f"1. n ≥ 30: {s['n']} → {'○' if ok[0] else '×'}")
    print(f"2. 平均ネット > 0 かつ t ≥ 2.0: {s['mean']:+.2f} bp、t {s['t']:.2f} → {'○' if ok[1] else '×'}")
    print(f"3. 価格 − コスト > 0: {s['pmc']:+.2f} bp → {'○' if ok[2] else '×'}")
    print(f"4. 5 分割のうち 3/5 以上がプラス: {s['splits_pos']}/5 → {'○' if ok[3] else '×'}")
    print("5. 台地 4 通り (N5 / N9 / H4 / H6) すべてで平均ネット > 0: " + " / ".join(f"{v:+.2f}" for v in plat) + f" → {'○' if ok[4] else '×'}")
    print(f"判定: {'生存バー通過' if all(ok) else '不合格'} ({sum(ok)}/5)")
    g1 = s["mmean"] - s["mse"] >= B103_MONTHLY * 100
    g2 = s["mdd"] >= MDD_LIMIT * 100
    print("\n## 前進ペーパーへの条件 (kinoko 2026-12-07、固定 §7・§12-1)")
    print(f"- 月次平均 − 標準誤差 ≥ +2.16%: {s['mmean']:+.2f}% − {s['mse']:.2f}% = {s['mmean'] - s['mse']:+.2f}% → {'○' if g1 else '×'}")
    print(f"- MaxDD ≥ −30%: {s['mdd']:.1f}% → {'○' if g2 else '×'}")
    print(f"- 前進ペーパーの条件: {'満たす' if all(ok) and g1 and g2 else '満たさない'}")

    print("\n## 本体の詳細")
    print(f"- 分解 (bp/件): 価格 {s['price']:+.2f} / FR {s['fr']:+.2f} / コスト {s['cost']:.2f}")
    print(f"- 勝率 {s['win']:.1f}%、平均の勝ち {s['avg_win']:+.1f} bp、平均の負け {s['avg_loss']:+.1f} bp、PF {s['pf']:.2f}")
    print(f"- 最悪のトレード {s['worst_trade']:+.1f} bp (建て {s['worst_trade_at']})、最悪日 {s['worst_day']:+.2f}% ({s['worst_day_at']})")
    im, nm = idle_months(t, eq)
    print(f"- 月次 ({s['months']} か月): 平均 {s['mmean']:+.2f}% (標準誤差 {s['mse']:.2f}%)、中央値 {s['med']:+.2f}%、最悪 {s['mworst']:+.2f}%、"
          f"建玉のない月 {im} / {nm}")
    print(f"- 月 5 万円に必要な原資: 月次平均で {fmt_cap(s['cap_mean'])}、月次中央値で {fmt_cap(s['cap_med'])} (B1-03 約 231 万円)")
    print(f"- 件数の内訳: {c}")
    print(f"- 手仕舞い: 時間 {int((t.kind == 'time').sum())}、損切り {int((t.kind == 'stop').sum())}")
    sd = short_days(bars)
    ts = t[[touches_short_day(x, sd) for _, x in t.iterrows()]]
    print(f"- 4 時間足が 6 本そろわない日に関わる取引 (収縮日〜手仕舞いの日): {len(ts)} 件、平均ネット "
          f"{(ts.net.mean() * 1e4 if len(ts) else float('nan')):+.1f} bp")
    print("\n## 内訳 (bp/件)")
    for col in ("side", "kind", "series"):
        for k, g in t.groupby(col):
            q = tstats(g.net)
            print(f"- {col}={k}: 件数 {q['n']}、平均ネット {q['mean']:+.2f}、t {q['t']:.2f}、勝率 {q['win']:.1f}%、"
                  f"価格 − コスト {(g.price - g.cost).mean() * 1e4:+.2f}")
    print("\n## 期間を分けた成績 (README ルール 8)")
    for name, g, e in (("2018-01〜2019-12 (現物代用)", t[t.entry_t < SPLIT], eq[eq.index <= SPLIT]),
                       ("2020-01〜2024-06 (先物)", t[t.entry_t >= SPLIT], eq[eq.index >= SPLIT])):
        q = tstats(g.net)
        e = e / e.iloc[0] * E0
        mr = monthly(e, E0)
        print(f"- {name}: 件数 {q['n']}、平均ネット {q['mean']:+.2f} bp、t {q['t']:.2f}、価格 − コスト {(g.price - g.cost).mean() * 1e4:+.2f} bp、"
              f"MaxDD {mdd(e) * 100:.1f}%、月次平均 {mr.mean() * 100:+.2f}%、月次中央値 {mr.median() * 100:+.2f}%")
    print("\n## 年別")
    for y, g in t.groupby(t.entry_t.dt.year):
        print(f"- {y}: 件数 {len(g)}、平均ネット {g.net.mean() * 1e4:+.2f} bp")

    tues = pd.date_range("2018-01-02", "2024-06-25", freq="W-TUE", tz="UTC")
    pw = weekly_from_daily(eq, tues)
    b = pd.read_csv("data/batch1_returns.csv")
    b = b[b.strategy == "B1-03"]
    b = pd.Series(b.net_return.values, index=pd.to_datetime(b.date, utc=True))
    j = pd.concat({"P1": pw, "B1": b}, axis=1, join="inner").dropna()
    print("\n## 重なり (週次、火曜起点)")
    print(f"- B1-03 (共通 {len(j)} 週): 相関 {j.P1.corr(j.B1):.3f}; MaxDD P1 {mdd((1 + j.P1).cumprod()) * 100:.2f}% / "
          f"B1-03 {mdd((1 + j.B1).cumprod()) * 100:.2f}% / 50/50 {mdd((1 + 0.5 * j.P1 + 0.5 * j.B1).cumprod()) * 100:.2f}%")
    e = pd.read_csv("data/f1_equity_BTCUSDT.csv", parse_dates=["date"]).set_index("date").equity.sort_index()
    f = e / e.shift(1).fillna(100_000.0) - 1  # X1・L1 (承認済み) と同じ週次化
    f.index = f.index.tz_localize("UTC")
    fw = pd.Series({w: (1 + f[(f.index >= w) & (f.index < w + 7 * DAY)]).prod() - 1 for w in pw.index if w >= f.index[0]})
    j = pd.concat({"P1": pw, "F1": fw}, axis=1, join="inner").dropna()
    print(f"- F1 BTC (共通 {len(j)} 週): 相関 {j.P1.corr(j.F1):.3f}; MaxDD P1 {mdd((1 + j.P1).cumprod()) * 100:.2f}% / "
          f"F1 {mdd((1 + j.F1).cumprod()) * 100:.2f}% / 50/50 {mdd((1 + 0.5 * j.P1 + 0.5 * j.F1).cumprod()) * 100:.2f}%")

    print("\n## Pine Script との突き合わせ用: 本体の最後の 20 件")
    cols = ["setup_d", "side", "hs", "ls", "trig_t", "entry_t", "entry_px", "exit_t", "exit_px", "kind"]
    print(t[cols].tail(20).to_string(index=False))

    for nh, (c, t, eq) in out.items():
        tag = f"N{nh[0]}-H{nh[1]}"
        t.to_csv(f"results/P1-trades-{tag}.csv", index=False)
        eq.to_csv(f"results/P1-equity-{tag}.csv", header=["equity"])


if __name__ == "__main__":
    main()
