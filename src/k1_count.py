"""【Claude】K1 の件数確認 (価格の損益は計算しない)。

固定した事前登録: prereg/K1-capitulation-reversal_2026-12-06.md (T-026)。
件数確認の前提 (固定ファイル §8、判定で承認): 本体の建てられる件数の下限 ≥ 400。満たさなければ検証に進まない。

出力するもの: イベントの件数、建てられる件数 (保有中・同時 3 つの上限・封印・翌日の始値の欠けで見送ったものを除く)、
その内訳 (期間・年・銘柄・先物/現物代用)、イベントの集中の度合い。本体 (Z=2.5, M=3.0, H=5) と台地 6 通り。
**建てた後の値動き・損益は計算も出力もしない。** シグナルの判定に必要な終値・売買代金・約定件数と、
建てる日の始値が存在するかどうかだけを使う。

データの取得は X1 の承認済みスクリプト (src/x1_backtest.py、9a78c5b) の関数を使う (同じ S3、同じ除外、同じキャッシュ形式)。
- 現物の日足: Binance 現物 USDT ペア (ステーブル・レバレッジ・トークンを除外)、2018-01〜2024-06 の月次ファイル。
- 先物の日足: 先物の期間かどうか (FR を計上する期間) の判定だけに使う。2019-09〜2024-06。
- 封印: 2024-07-01 以降の行を読み込んだらエラー終了 (x1_backtest.month_rows のガード)。手仕舞いが 2024-07-01 00:00 以降の建玉は見送る。

実行: python3 -I src/k1_count.py <キャッシュ用ディレクトリ>
"""
import concurrent.futures as cf
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import x1_backtest as x1  # noqa: E402  (承認済みの取得関数を使う)

WIN = 30          # 直前 30 日の窓 (固定の設計選択)
TOP = 30          # ユニバースの銘柄数 (固定)
SLOTS = 3         # 同時に持つ建玉の上限 (固定)
BASE = dict(Z=2.5, M=3.0, H=5)
PLATEAU = [dict(BASE, Z=2.0), dict(BASE, Z=3.0), dict(BASE, M=2.4), dict(BASE, M=3.6), dict(BASE, H=4), dict(BASE, H=6)]
SEAL = pd.Timestamp("2024-07-01", tz="UTC")
SPLIT = pd.Timestamp("2020-01-01", tz="UTC")
PREMISE_N = 400
DAY = pd.Timedelta("1D")


# ---------------------------------------------------------------- データ
def load(cache):
    """現物の日足 (始値・終値・売買代金・約定件数) を横長の表に、先物の日足は存在する日の集合に。"""
    _, pre = x1.list_s3(x1.SPOT_PREFIX)
    syms = [p[len(x1.SPOT_PREFIX):].strip("/") for p in pre]
    syms = [s for s in syms if s.endswith("USDT") and len(s) > 4]
    keep = x1.keep_bases(syms)
    syms = sorted(s for s in syms if s[:-4] in keep)
    with cf.ThreadPoolExecutor(8) as ex:
        mlist = dict(zip(syms, ex.map(x1.spot_months, syms)))
    jobs = [("spot", s, y, m) for s in syms for (y, m) in mlist[s]]
    jobs += [("fut", s, y, m) for s in syms if mlist[s] for (y, m) in x1.months((2019, 9))]
    with cf.ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda j: x1.month_rows(*j, cache), jobs))
    by = {}
    for (k, s, y, m), rows in zip(jobs, res):
        if rows:
            by.setdefault((k, s), []).extend(rows)
    cols = {"open": 1, "close": 4, "qv": 7, "trades": 8}
    spot, fut_days = {c: {} for c in cols}, {}
    for (k, s), rows in by.items():
        t = pd.to_datetime([int(r[0]) for r in rows], unit="ms", utc=True)
        if k == "fut":
            fut_days[s] = set(t)
            continue
        for c, i in cols.items():
            spot[c][s] = pd.Series([float(r[i]) for r in rows], index=t)
    wide = {}
    for c in cols:
        df = pd.DataFrame({s: v[~v.index.duplicated()] for s, v in spot[c].items()}).sort_index()
        wide[c] = df.reindex(pd.date_range(df.index.min(), df.index.max(), freq="D"))
    if wide["close"].index.max() >= SEAL:
        raise RuntimeError("封印ガード")
    return wide, fut_days


# ---------------------------------------------------------------- 特徴量 (すべてイベントの日より前のデータで決まる)
def features(w):
    close, qv, trades = w["close"], w["qv"], w["trades"]
    ok = close.notna() & (close > 0)
    # ユニバース (X1 の universe(spot, d=t−1, L=30) と同じ定義): t−31〜t−1 の 31 日がそろい終値が正、
    # t−30〜t−1 の 30 日の売買代金の合計が上位 30 (同額なら銘柄名の順)。加えて、イベントの日 t の日足があること。
    full = ok.astype(float).rolling(WIN + 1).sum().shift(1).eq(WIN + 1)
    qv30 = qv.rolling(WIN).sum().shift(1).where(full)
    names = np.array(qv30.columns)
    inuniv = pd.DataFrame(False, index=qv30.index, columns=qv30.columns)
    for d, row in qv30.iterrows():
        v = row.dropna()
        if len(v):
            order = sorted(v.index, key=lambda s: (-v[s], s))[:TOP]
            inuniv.loc[d, order] = True
    inuniv &= ok & trades.notna()
    ret = close / close.shift(1) - 1
    sigma = ret.rolling(WIN).std(ddof=1).shift(1)
    med = trades.rolling(WIN).median().shift(1)
    return dict(inuniv=inuniv, ret=ret, sigma=sigma, med=med, trades=trades, open=w["open"], names=names)


# ---------------------------------------------------------------- 件数
def count(f, fut_days, p):
    Z, M, H = p["Z"], p["M"], p["H"]
    ev = f["inuniv"] & (f["ret"] <= -Z * f["sigma"]) & (f["trades"] >= M * f["med"]) & (f["sigma"] > 0) & (f["med"] > 0)
    rows = []
    for d, row in ev.iterrows():
        for s in row.index[row.values]:
            rows.append(dict(day=d, coin=s, zs=float(f["ret"].at[d, s] / f["sigma"].at[d, s])))
    e = pd.DataFrame(rows, columns=["day", "coin", "zs"])
    e["status"] = ""
    last_day = {s: f["open"][s].last_valid_index() for s in f["open"].columns}
    held = {}      # coin -> 手仕舞いの時刻
    taken = []
    for d, g in e.sort_values(["day", "zs", "coin"]).groupby("day", sort=True):
        entry = d + DAY
        held = {c: x for c, x in held.items() if x > entry}  # 手仕舞いが建てる時刻以前なら空く (同じ時刻は手仕舞いが先)
        for i, r in g.iterrows():
            exit_t = entry + H * DAY
            if exit_t >= SEAL:
                e.at[i, "status"] = "sealed"
            elif entry not in f["open"].index or pd.isna(f["open"].at[entry, r.coin]):
                e.at[i, "status"] = "no_open"
            elif r.coin in held:
                e.at[i, "status"] = "busy"
            elif len(held) >= SLOTS:
                e.at[i, "status"] = "cap"
            else:
                e.at[i, "status"] = "taken"
                # 保有中に上場廃止なら、最後の日足の日の終わりで手仕舞い (実装上は最後の日の翌日 0:00 に空く)
                held[r.coin] = min(exit_t, last_day[r.coin] + DAY)
                taken.append(i)
    e["venue"] = [("fut" if (r.day + DAY) in fut_days.get(r.coin, ()) else "spot") for r in e.itertuples()]
    e["status"] = e["status"].astype(str)
    return e


def summarize(e, tag):
    t = e[e.status == "taken"]
    out = dict(tag=tag, events=len(e), taken=len(t), busy=int((e.status == "busy").sum()), cap=int((e.status == "cap").sum()),
               sealed=int((e.status == "sealed").sum()), no_open=int((e.status == "no_open").sum()),
               taken_1819=int((t.day < SPLIT).sum()), taken_2024=int((t.day >= SPLIT).sum()),
               fut=int((t.venue == "fut").sum()), spot=int((t.venue == "spot").sum()))
    return out


def main():
    cache = sys.argv[1]
    w, fut_days = load(cache)
    f = features(w)
    print(f"データ: 現物 USDT ペア {w['close'].shape[1]}、日数 {w['close'].shape[0]} "
          f"({w['close'].index.min().date()}〜{w['close'].index.max().date()})、先物の日足があるペア {len(fut_days)}")
    nu = f["inuniv"].sum(axis=1)
    print(f"ユニバースの銘柄数 (日次): 30 に届いた最初の日 {nu[nu >= TOP].index.min().date()}、"
          f"30 未満の日 {int(((nu > 0) & (nu < TOP)).sum())}、0 の日 {int((nu == 0).sum())}")
    res = {}
    for p in [BASE] + PLATEAU:
        e = count(f, fut_days, p)
        res[tuple(p.values())] = e
    print("\n## 件数 (本体と台地 6 通り)")
    print("| 区分 | Z | M | H | イベント | 建てられる | 保有中で無視 | 同時 3 つの上限 | 封印 | 翌日の始値なし | 2018-2019 | 2020-2024/06 | 先物 | 現物代用 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for p in [BASE] + PLATEAU:
        s = summarize(res[tuple(p.values())], "")
        print(f"| {'本体' if p == BASE else '台地'} | {p['Z']} | {p['M']} | {p['H']} | {s['events']} | **{s['taken']}** | {s['busy']} | "
              f"{s['cap']} | {s['sealed']} | {s['no_open']} | {s['taken_1819']} | {s['taken_2024']} | {s['fut']} | {s['spot']} |")
    e = res[tuple(BASE.values())]
    t = e[e.status == "taken"]
    s = summarize(e, "")
    print(f"\n## 検出力の前提 (固定ファイル §8): 本体の建てられる件数 {s['taken']} → "
          f"{'満たす' if s['taken'] >= PREMISE_N else '満たさない'} (前提 ≥ {PREMISE_N})")
    print(f"- 仮定 (SD 1,500 bp) のもとで t = 2.0 に必要な平均ネット: 約 {2 * 1500 / np.sqrt(max(s['taken'], 1)):.0f} bp")
    print("\n## 本体の内訳")
    print("- 年別 (建てられる件数 / イベント): " + ", ".join(
        f"{y}: {int((t.day.dt.year == y).sum())} / {int((e.day.dt.year == y).sum())}" for y in range(2018, 2025)))
    print("- 月別の建てられる件数: 0 件の月 " + str(int((t.groupby(t.day.dt.tz_localize(None).dt.to_period('M')).size()
                                              .reindex(pd.period_range('2018-02', '2024-06', freq='M'), fill_value=0) == 0).sum()))
          + " / 77 か月、1 か月の最大 " + str(int(t.groupby(t.day.dt.tz_localize(None).dt.to_period('M')).size().max())))
    top = t.coin.value_counts()
    print(f"- 銘柄数 {t.coin.nunique()}; 上位 10: " + ", ".join(f"{c} {n}" for c, n in top.head(10).items()))
    print(f"- BTC・ETH {int(t.coin.isin(['BTCUSDT', 'ETHUSDT']).sum())}、その他 {int((~t.coin.isin(['BTCUSDT', 'ETHUSDT'])).sum())}")
    per_day = e.groupby("day").size()
    print(f"- イベントの集中: イベントのある日 {len(per_day)}、1 日のイベント数 中央値 {per_day.median():.0f}・最大 {per_day.max()} "
          f"({per_day.idxmax().date()})、4 件以上の日 {int((per_day >= 4).sum())}")
    if "BTCUSDT" in f["ret"].columns:
        btc_crash = f["ret"]["BTCUSDT"] <= -2.5 * f["sigma"]["BTCUSDT"]
        hit = t.day.map(lambda d: bool(btc_crash.get(d, False)))
        print(f"- BTC の r ≤ −2.5σ の日と重なった建玉: {int(hit.sum())} / {len(t)} ({hit.mean() * 100:.1f}%)")
    print("\n## 台地の内訳 (建てられる件数の年別)")
    for p in PLATEAU:
        tt = res[tuple(p.values())]
        tt = tt[tt.status == "taken"]
        print(f"- Z {p['Z']} M {p['M']} H {p['H']}: " + ", ".join(f"{y} {int((tt.day.dt.year == y).sum())}" for y in range(2018, 2025)))


if __name__ == "__main__":
    main()
