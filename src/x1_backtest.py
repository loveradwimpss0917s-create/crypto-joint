"""【Claude】X1 backtest: 売買代金の水準による週次 XS (流動性プレミアム、β 中立)。

固定した事前登録: prereg/X1-liquidity-level-xs_2026-12-06.md
実装上の解釈   : prereg/X1-implementation-notes_2026-12-06.md (§J の 3 点は T-017 判定で承認済み)
パラメーターの変更・追加探索はしない。実行は本体 (L=30, U=30) と台地 4 通りの 1 回だけ。

封印: 取得する月は 2024-06 まで。2024-07-01 以降の行が 1 つでもあればエラー終了 (現物・先物・FR とも)。
取得したファイルは作業用のキャッシュ (第 1 引数のディレクトリ) に保存し、再取得しない。

実行: python3 -I src/x1_backtest.py <キャッシュ用ディレクトリ>
"""
import concurrent.futures as cf
import csv
import http.client
import io
import math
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

BASE = (30, 30)  # (L, U)
PLATEAU = [(24, 30), (36, 30), (30, 24), (30, 36)]
N_LEG, MIN_UNIVERSE, K_MAX = 5, 15, 2.0
MAJORS = {"BTCUSDT", "ETHUSDT"}
FIRST_T, LAST_T = pd.Timestamp("2018-01-09", tz="UTC"), pd.Timestamp("2024-06-18", tz="UTC")
SPLIT = pd.Timestamp("2020-01-01", tz="UTC")
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
HOST = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
SPOT_PREFIX = "data/spot/monthly/klines/"
URLS = {
    "spot": HOST + "/data/spot/monthly/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip",
    "fut": HOST + "/data/futures/um/monthly/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip",
    "fr": HOST + "/data/futures/um/monthly/fundingRate/{s}/{s}-fundingRate-{y}-{m:02d}.zip",
}
NS = {"s": "http://s3.amazonaws.com/doc/2006-03-01/"}
STABLE = {"USDC", "TUSD", "PAX", "USDP", "BUSD", "DAI", "FDUSD", "USDS", "USDSB", "SUSD", "UST", "USTC",
          "EUR", "GBP", "AUD", "BRL", "TRY", "RUB", "BIDR", "IDRT", "BVND", "PAXG"}
DAY = pd.Timedelta("1D")


def cost_of(sym):
    return 0.0008 if sym in MAJORS else 0.0010


# ---------------------------------------------------------------- 取得
def get(url):
    for attempt in range(5):
        try:
            return urllib.request.urlopen(url, timeout=120).read()
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def list_s3(prefix, delimiter="/"):
    keys, prefixes, token = [], [], None
    while True:
        q = {"list-type": "2", "prefix": prefix, "delimiter": delimiter}
        if token:
            q["continuation-token"] = token
        root = ET.fromstring(get(HOST + "/?" + urllib.parse.urlencode(q)))
        keys += [e.text for e in root.findall("s:Contents/s:Key", NS)]
        prefixes += [e.text for e in root.findall("s:CommonPrefixes/s:Prefix", NS)]
        if root.findtext("s:IsTruncated", namespaces=NS) != "true":
            return keys, prefixes
        token = root.findtext("s:NextContinuationToken", namespaces=NS)


def keep_bases(symbols):
    """実装メモ A-4・A-5 の除外 (x1_start_count.py と同じ)。"""
    b = {s[:-4] for s in symbols}
    lev = set()
    for x in b:
        for a, c in (("UP", "DOWN"), ("BULL", "BEAR")):
            if x.endswith(a) and x[: -len(a)] + c in b:
                lev |= {x, x[: -len(a)] + c}
    return {x for x in b if x not in STABLE and x not in lev}


def months(first=(2018, 1)):
    y, m = first
    while (y, m) <= (2024, 6):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def month_rows(kind, sym, y, m, cache):
    p = os.path.join(cache, kind, sym, f"{y}-{m:02d}.pkl")
    if os.path.exists(p):
        with open(p, "rb") as f:
            return pickle.load(f)
    try:
        raw = get(URLS[kind].format(s=urllib.parse.quote(sym), y=y, m=m))
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        rows = None
    else:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            text = z.read(z.namelist()[0]).decode()
        rows = [r for r in csv.reader(io.StringIO(text)) if r and r[0].isdigit()]
        for r in rows:
            if int(r[0]) >= SEAL_MS:
                raise RuntimeError(f"{kind} {sym}: 2024-07-01 以降の行 — 封印ガード")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        pickle.dump(rows, f)
    return rows


def spot_months(sym):
    """一覧の月次ファイル名から、2024-06 までに存在する月を得る (ファイル名だけ)。"""
    keys, _ = list_s3(f"{SPOT_PREFIX}{sym}/1d/", delimiter="")
    pat = re.compile(r"-1d-(\d{4})-(\d{2})\.zip$")
    return sorted({(int(g.group(1)), int(g.group(2))) for k in keys if (g := pat.search(k))
                   and (int(g.group(1)), int(g.group(2))) <= (2024, 6) and (int(g.group(1)), int(g.group(2))) >= (2018, 1)})


def load(cache):
    """spot: {sym: DataFrame(open, close, qv)}, fut: {sym: DataFrame(open, close)}, fr: {sym: Series}."""
    _, pre = list_s3(SPOT_PREFIX)
    syms = [p[len(SPOT_PREFIX):].strip("/") for p in pre]
    syms = [s for s in syms if s.endswith("USDT") and len(s) > 4]
    keep = keep_bases(syms)
    syms = sorted(s for s in syms if s[:-4] in keep)
    with cf.ThreadPoolExecutor(8) as ex:
        mlist = dict(zip(syms, ex.map(spot_months, syms)))
    jobs = [("spot", s, y, m) for s in syms for (y, m) in mlist[s]]
    # 先物・FR は、2024-06 までに現物の日足があるペア (ユニバースに入りうるもの) だけ取得する。
    # ユニバースは現物だけで決まり、先物・FR はユニバースの銘柄にしか使わないので、結果は変わらない。
    # (T-020 実行 1 回目の修正: 2024-07 以降に上場した、名前に ASCII 以外の文字を含むペアの URL でエラー終了したため)
    jobs += [(k, s, y, m) for s in syms if mlist[s] for k in ("fut", "fr") for (y, m) in months((2019, 9))]
    with cf.ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda j: month_rows(*j, cache), jobs))
    by = {}
    for (k, s, y, m), rows in zip(jobs, res):
        if rows:
            by.setdefault((k, s), []).extend(rows)
    spot, fut, fr = {}, {}, {}
    for (k, s), rows in by.items():
        if k == "fr":
            t = pd.DatetimeIndex(pd.to_datetime([int(r[0]) for r in rows], unit="ms", utc=True)).floor("h")
            fr[s] = pd.Series([float(r[-1]) for r in rows], index=t).sort_index()
            continue
        df = pd.DataFrame({"open": [float(r[1]) for r in rows], "close": [float(r[4]) for r in rows],
                           "qv": [float(r[7]) for r in rows]},
                          index=pd.to_datetime([int(r[0]) for r in rows], unit="ms", utc=True))
        df = df[~df.index.duplicated()].sort_index()
        (spot if k == "spot" else fut)[s] = df if k == "spot" else df[["open", "close"]]
    return spot, fut, fr


# ---------------------------------------------------------------- 戦略
def universe(spot, d, L, U):
    """実装メモ B: d−L〜d の L+1 日がそろい終値が正のペアを、L 日の売買代金合計の降順に上位 U。"""
    days = pd.date_range(d - L * DAY, d, freq="D")
    qv = {}
    for s, k in spot.items():
        if k.index[0] > days[0] or k.index[-1] < d:
            continue
        if not days.isin(k.index).all():
            continue
        w = k.loc[days]
        if (w.close <= 0).any():
            continue
        qv[s] = float(w.qv.iloc[1:].sum())
    order = sorted(qv, key=lambda s: (-qv[s], s))
    return order[:U], days


def beta(spot, s, days):
    r = spot[s].close.loc[days].pct_change().iloc[1:]
    b = spot["BTCUSDT"].close.loc[days].pct_change().iloc[1:]
    if s == "BTCUSDT":
        return 1.0
    v = b.var(ddof=1)
    return float(r.cov(b) / v) if v > 0 else float("nan")


def venue_price(spot, fut, s, t):
    """建てる火曜 t の取引先と始値 (実装メモ D-1)。"""
    if s in fut and t in fut[s].index:
        return "fut", fut[s].at[t, "open"]
    return "spot", spot[s].at[t, "open"] if t in spot[s].index else None


def exit_price(src, s, t, x):
    """手仕舞いの価格と時刻 (実装メモ D-2)。t+7 の始値がなければ、t〜t+6 の最後の終値。"""
    k = src[s]
    if x in k.index:
        return k.at[x, "open"], x, False
    w = k[(k.index >= t) & (k.index < x)]
    last = w.index[-1]
    return w.close.iloc[-1], last + DAY, True


def run(spot, fut, fr, L, U):
    weeks = []
    for t in pd.date_range(FIRST_T, LAST_T, freq="W-TUE"):
        d, x = t - DAY, t + 7 * DAY
        uni, days = universe(spot, d, L, U)
        if len(uni) < MIN_UNIVERSE or "BTCUSDT" not in spot or not days.isin(spot["BTCUSDT"].index).all():
            weeks.append(dict(t=t, traded=False))
            continue
        asc = uni[::-1]  # 売買代金の昇順
        longs, shorts = asc[:N_LEG], asc[-N_LEG:]
        bl = np.nanmean([beta(spot, s, days) for s in longs])
        bs = np.nanmean([beta(spot, s, days) for s in shorts])
        if not (bl > 0):
            k, kflag = 0.0, "low"
        elif not (bs > 0):
            k, kflag = K_MAX, "bs<=0"
        else:
            k = bl / bs
            kflag = "cap" if k > K_MAX else ""
            k = min(k, K_MAX)
        w = {s: 0.5 / N_LEG for s in longs}
        if k > 0:
            w.update({s: -0.5 * k / N_LEG for s in shorts})
        legs, ok = {}, True
        for s, wi in w.items():
            v, p0 = venue_price(spot, fut, s, t)
            if p0 is None:
                ok = False
                break
            src = fut if v == "fut" else spot
            p1, tx, delisted = exit_price(src, s, t, x)
            f = 0.0
            if v == "fut" and s in fr:
                f = float(-wi * fr[s][(fr[s].index > t) & (fr[s].index <= tx)].sum())
            legs[s] = dict(w=wi, venue=v, price=wi * (p1 / p0 - 1), fund=f, delisted=delisted)
        if not ok:
            weeks.append(dict(t=t, traded=False))
            continue
        weeks.append(dict(t=t, traded=True, w=w, legs=legs, k=k, kflag=kflag, bl=bl, bs=bs, n_uni=len(uni)))
    while weeks and not weeks[0]["traded"]:
        weeks.pop(0)
    recs = []
    for i, wk in enumerate(weeks):
        if not wk["traded"]:
            recs.append(dict(t=wk["t"], traded=False))
            continue
        prev = {}
        if i > 0 and weeks[i - 1]["traded"]:
            prev = {s: l["w"] for s, l in weeks[i - 1]["legs"].items() if not l["delisted"]}
        nxt = i + 1 < len(weeks) and weeks[i + 1]["traded"]
        w, legs = wk["w"], wk["legs"]
        cost = {s: abs(w.get(s, 0.0) - prev.get(s, 0.0)) * cost_of(s) for s in set(prev) | set(w)}
        for s, l in legs.items():
            if l["delisted"] or not nxt:
                cost[s] += abs(l["w"]) * cost_of(s)
        side = {s: (1 if w.get(s, prev.get(s, 0)) > 0 else -1) for s in cost}
        r = dict(t=wk["t"], traded=True,
                 price=sum(l["price"] for l in legs.values()), fr=sum(l["fund"] for l in legs.values()),
                 cost=sum(cost.values()), k=wk["k"], kflag=wk["kflag"], beta_long=wk["bl"], beta_short=wk["bs"],
                 n_universe=wk["n_uni"], n_delisted=sum(l["delisted"] for l in legs.values()),
                 n_spot_legs=sum(l["venue"] == "spot" for l in legs.values()), n_legs=len(legs),
                 longs=",".join(sorted(s for s in w if w[s] > 0)), shorts=",".join(sorted(s for s in w if w[s] < 0)))
        for nm, sg in (("long", 1), ("short", -1)):
            r[f"{nm}_price"] = sum(l["price"] for l in legs.values() if np.sign(l["w"]) == sg)
            r[f"{nm}_fr"] = sum(l["fund"] for l in legs.values() if np.sign(l["w"]) == sg)
            r[f"{nm}_cost"] = sum(v for s, v in cost.items() if side[s] == sg)
        r["net"] = r["price"] + r["fr"] - r["cost"]
        recs.append(r)
    if not recs:
        return pd.DataFrame(columns=["traded"])
    return pd.DataFrame(recs).set_index("t")


# ---------------------------------------------------------------- 集計
def mdd(r):
    eq = (1 + r).cumprod()
    return float((eq / eq.cummax() - 1).min())


def stats(tr):
    x = tr.net.astype(float)
    n = len(x)
    if n < 2:
        return dict(n=n)
    sp = np.array_split(x.values, 5)
    return dict(n=n, mean_bp=x.mean() * 1e4, t=x.mean() / x.std(ddof=1) * math.sqrt(n), win=(x > 0).mean() * 100,
                pmc_bp=(tr.price - tr.cost).mean() * 1e4, price_bp=tr.price.mean() * 1e4, fr_bp=tr.fr.mean() * 1e4,
                cost_bp=tr.cost.mean() * 1e4, splits=[v.mean() * 1e4 for v in sp],
                splits_pos=int(sum(v.mean() > 0 for v in sp)), total=((1 + x).prod() - 1) * 100,
                mdd=mdd(x) * 100, worst=x.min() * 100, worst_at=x.idxmin().date(),
                sharpe=x.mean() / x.std(ddof=1) * math.sqrt(52), first=x.index[0].date(), last=x.index[-1].date())


def btc_weekly(spot, idx):
    b = spot["BTCUSDT"]
    return pd.Series({t: b.at[t + 7 * DAY, "open"] / b.at[t, "open"] - 1 for t in idx
                      if t in b.index and t + 7 * DAY in b.index})


def realized_beta(y, b):
    j = pd.concat({"y": y, "b": b}, axis=1, join="inner").dropna()
    return float(j.y.cov(j.b) / j.b.var()) if len(j) > 2 else float("nan")


def main():
    cache = sys.argv[1]
    spot, fut, fr = load(cache)
    res = {p: run(spot, fut, fr, *p) for p in [BASE] + PLATEAU}
    print("| L | U | 区分 | 週数 | 平均ネット (bp/週) | t | 勝率 | 価格 − コスト (bp) | 5 分割 | 合計 | MaxDD | 最悪週 | Sharpe (×√52) | 期間 | 取引しなかった週 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for p, df in res.items():
        tr = df[df.traded.astype(bool)]
        s = stats(tr)
        print(f"| {p[0]} | {p[1]} | {'本体' if p == BASE else '台地'} | {s['n']} | {s['mean_bp']:+.2f} | {s['t']:.2f} | {s['win']:.1f}% | "
              f"{s['pmc_bp']:+.2f} | {s['splits_pos']}/5 (" + " / ".join(f"{v:+.1f}" for v in s["splits"]) +
              f") | {s['total']:+.1f}% | {s['mdd']:.1f}% | {s['worst']:+.2f}% ({s['worst_at']}) | {s['sharpe']:.2f} | "
              f"{s['first']}〜{s['last']} | {int((~df.traded.astype(bool)).sum())} |")
    df = res[BASE]
    tr = df[df.traded.astype(bool)]
    s = stats(tr)
    print(f"\n分解 (bp/週): 価格 {s['price_bp']:+.2f} / FR {s['fr_bp']:+.2f} / コスト {s['cost_bp']:.2f}")
    print("\n期間を分けた成績 (README ルール 8):")
    for nm, part in (("2018-01〜2019-12", tr[tr.index < SPLIT]), ("2020-01〜2024-06", tr[tr.index >= SPLIT])):
        q = stats(part)
        if q.get("n", 0) >= 2:
            print(f"- {nm}: 週数 {q['n']}、平均ネット {q['mean_bp']:+.2f} bp、t {q['t']:.2f}、価格 − コスト {q['pmc_bp']:+.2f} bp、"
                  f"価格 {q['price_bp']:+.2f} / FR {q['fr_bp']:+.2f} / コスト {q['cost_bp']:.2f}")
        else:
            print(f"- {nm}: 週数 {q.get('n', 0)}")
    bw = btc_weekly(spot, tr.index)
    print("\n脚別 (bp/週、名目への寄与) と実現ボラティリティ (診断):")
    for nm in ("long", "short"):
        c = tr[f"{nm}_price"] + tr[f"{nm}_fr"] - tr[f"{nm}_cost"]
        notional = 0.5 if nm == "long" else 0.5 * tr.k.replace(0, np.nan)
        per_unit = (tr[f"{nm}_price"] / (notional if nm == "long" else -notional)).dropna()
        print(f"- {nm}: 価格 {tr[f'{nm}_price'].mean()*1e4:+.2f} / FR {tr[f'{nm}_fr'].mean()*1e4:+.2f} / "
              f"コスト {tr[f'{nm}_cost'].mean()*1e4:.2f} / ネット {c.mean()*1e4:+.2f}; "
              f"寄与の週次標準偏差 {c.std()*1e4:.1f} bp (年率 {c.std()*math.sqrt(52)*100:.1f}%); "
              f"名目 1 あたりの週次標準偏差 {per_unit.std()*100:.2f}% (年率 {per_unit.std()*math.sqrt(52)*100:.1f}%); "
              f"実際の β {realized_beta(tr[f'{nm}_price'], bw):+.3f}")
    print(f"- 合計: 実際の β (週次ネット対 BTC) {realized_beta(tr.net, bw):+.3f}")
    print(f"\nk: 平均 {tr.k.mean():.3f}、最小 {tr.k.min():.3f}、最大 {tr.k.max():.3f}; 上限 2 に当たった週 "
          f"{int((tr.kflag == 'cap').sum())}、ショート脚の β ≤ 0 で k=2 の週 {int((tr.kflag == 'bs<=0').sum())}、"
          f"ロング脚の β ≤ 0 で k=0 の週 {int((tr.kflag == 'low').sum())}")
    for nm, part in (("2018-01〜2019-12", tr[tr.index < SPLIT]), ("2020-01〜2024-06", tr[tr.index >= SPLIT])):
        if len(part):
            print(f"現物で代用した脚の割合 ({nm}): {part.n_spot_legs.sum() / part.n_legs.sum() * 100:.1f}%")
    print(f"上場廃止で手仕舞った件数: {int(tr.n_delisted.sum())}")
    print(f"ユニバースの銘柄数: 平均 {tr.n_universe.mean():.1f}、最小 {tr.n_universe.min()}、U 未満の週 {int((tr.n_universe < BASE[1]).sum())}")
    print("\n年別:", {y: dict(n=len(g), mean_bp=round(g.net.mean() * 1e4, 2), total=round(((1 + g.net).prod() - 1) * 100, 2))
                      for y, g in tr.groupby(tr.index.year)})
    x = tr.net.astype(float)
    b = pd.read_csv("data/batch1_returns.csv")
    b = b[b.strategy == "B1-03"]
    b = pd.Series(b.net_return.values, index=pd.to_datetime(b.date, utc=True))
    j = pd.concat({"X1": x, "B1": b}, axis=1, join="inner")
    print(f"\n重なり B1-03 (共通 {len(j)} 週): 相関 {j.X1.corr(j.B1):.3f}; MaxDD X1 {mdd(j.X1)*100:.2f}% / B1-03 {mdd(j.B1)*100:.2f}% / "
          f"50/50 {mdd(0.5*j.X1+0.5*j.B1)*100:.2f}% / X1 50%+現金 {mdd(0.5*j.X1)*100:.2f}% / B1-03 50%+現金 {mdd(0.5*j.B1)*100:.2f}%")
    e = pd.read_csv("data/f1_equity_BTCUSDT.csv", parse_dates=["date"]).set_index("date").equity.sort_index()
    f = e / e.shift(1).fillna(100_000.0) - 1
    f.index = f.index.tz_localize("UTC")
    xs = x[x.index >= f.index[0]]
    fw = pd.Series({t: (1 + f[(f.index >= t) & (f.index < t + 7 * DAY)]).prod() - 1 for t in xs.index})
    j = pd.concat({"X1": xs, "F1": fw}, axis=1, join="inner")
    print(f"重なり F1 BTC (共通 {len(j)} 週): 相関 {j.X1.corr(j.F1):.3f}; MaxDD X1 {mdd(j.X1)*100:.2f}% / F1 {mdd(j.F1)*100:.2f}% / "
          f"50/50 {mdd(0.5*j.X1+0.5*j.F1)*100:.2f}% / X1 50%+現金 {mdd(0.5*j.X1)*100:.2f}% / F1 50%+現金 {mdd(0.5*j.F1)*100:.2f}%")
    for p, d in res.items():
        d.to_csv(f"results/X1-weeks-L{p[0]}-U{p[1]}.csv")


if __name__ == "__main__":
    main()
