"""【Claude】Z1 backtest: チェーン TVL に対する割安さの週次 XS。

固定した事前登録: prereg/Z1-chain-tvl-value-xs_2026-12-05.md (コミット 91f00ff)
実装上の解釈   : prereg/Z1-implementation-notes_2026-12-05.md
パラメーターの変更・追加探索はしない。実行は本体 (L=30) と台地 (L=24/36) の 1 回だけ。

封印:
  - 日足・FR (data.binance.vision): 2024-07-01 以降の行が 1 つでもあればエラー終了。
  - TVL (api.llama.fi、期間を指定できない): README 運用ルール 9 の破棄の設計。
    受信直後に 2024-06-30 より後の行を破棄し、その前に値・件数を使う処理を挟まない。
    形式が想定外ならエラー終了 (メッセージに値・件数を含めない)。

実行: python3 -I src/z1_backtest.py [本体の週ごとの記録の出力先 CSV]
台地 (L=24/36) の週ごとの記録は results/Z1-weeks-L24.csv / results/Z1-weeks-L36.csv に保存する。
"""
import csv
import datetime as dt
import http.client
import io
import json
import math
import sys
import time
import urllib.error
import urllib.request
import zipfile

import numpy as np
import pandas as pd

CHAINS = {  # 銘柄: DefiLlama のチェーン名 (T-014 で有効を確認)
    "ETH": "Ethereum", "BNB": "BSC", "SOL": "Solana", "AVAX": "Avalanche",
    "TRX": "Tron", "NEAR": "Near", "ADA": "Cardano",
}
MAJORS = {"ETH"}  # 固定ファイル §5: ETH 0.08%、それ以外 0.10%
BASE_L, PLATEAU = 30, [24, 36]
N_LEG, W_LEG, MIN_COINS = 2, 0.25, 6
FIRST_T, LAST_T = pd.Timestamp("2020-01-07", tz="UTC"), pd.Timestamp("2024-06-18", tz="UTC")
SEAL = dt.datetime(2024, 7, 1, tzinfo=dt.timezone.utc)
SEAL_S, SEAL_MS = int(SEAL.timestamp()), int(SEAL.timestamp() * 1000)
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/futures/um/monthly"
KL_URL = S3 + "/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip"
FR_URL = S3 + "/fundingRate/{s}/{s}-fundingRate-{y}-{m:02d}.zip"
TVL_URL = "https://api.llama.fi/v2/historicalChainTvl/{c}"
DAY = pd.Timedelta("1D")


def cost_of(coin):
    return 0.0008 if coin in MAJORS else 0.0010


# ---------------------------------------------------------------- 取得
def fetch(url):
    for attempt in range(5):
        try:
            return urllib.request.urlopen(url, timeout=120).read()
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


class SealError(Exception):
    pass


def discard_sealed_tvl(raw):
    """受信直後の破棄 (README ルール 9)。2024-07-01 00:00 UTC より前の (日付, tvl) だけを返す。

    破棄の前に値・件数を使う処理はない。形式が想定外なら、値・件数を含まないメッセージで SealError。
    """
    try:
        data = json.loads(raw)
    except Exception:
        raise SealError("JSON として解析できない") from None
    del raw
    if not isinstance(data, list):
        raise SealError("応答がリストでない")
    kept = []
    for row in data:
        if not isinstance(row, dict) or "date" not in row or "tvl" not in row:
            raise SealError("日付または TVL の欄がない行がある")
        d = row["date"]
        if isinstance(d, str) and d.isdigit():
            d = int(d)
        if not isinstance(d, int) or isinstance(d, bool):
            raise SealError("日付の形式が想定外")
        if d >= SEAL_S:
            continue  # 封印期間の行: 値を取り出さずに捨てる
        v = row["tvl"]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise SealError("TVL の形式が想定外")
        kept.append((d, float(v)))
    del data
    return kept


def tvl_series(kept):
    idx = pd.to_datetime([d for d, _ in kept], unit="s", utc=True).floor("D")
    s = pd.Series([v for _, v in kept], index=idx).sort_index()
    if s.index.has_duplicates:
        raise SealError("同じ日付の行が複数ある")
    if len(s) and s.index.max() >= pd.Timestamp(SEAL):
        raise SealError("破棄の後に封印期間の行が残っている")
    return s


def months():
    y, m = 2020, 1
    while (y, m) <= (2024, 6):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def rows(tmpl, sym):
    out = []
    for y, m in months():
        try:
            raw = fetch(tmpl.format(s=sym, y=y, m=m))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            text = z.read(z.namelist()[0]).decode()
        for r in csv.reader(io.StringIO(text)):
            if r and r[0].isdigit():
                if int(r[0]) >= SEAL_MS:
                    raise RuntimeError(f"{sym}: 2024-07-01 以降の行 — 封印ガード")
                out.append(r)
    return out


def load():
    """tvl: {coin: Series(日付→TVL)}, kl: {coin: DataFrame(open, close)}, fr: {coin: Series(1時間単位の時刻→率)}."""
    asof = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    tvl, kl, fr = {}, {}, {}
    for c, name in CHAINS.items():
        tvl[c] = tvl_series(discard_sealed_tvl(fetch(TVL_URL.format(c=name))))
    for c in CHAINS:
        s = c + "USDT"
        k = pd.DataFrame([(int(r[0]), float(r[1]), float(r[4])) for r in rows(KL_URL, s)],
                         columns=["t", "open", "close"])
        k.index = pd.to_datetime(k.t, unit="ms", utc=True)
        kl[c] = k[["open", "close"]].sort_index()
        f = pd.DataFrame([(int(r[0]), float(r[-1])) for r in rows(FR_URL, s)], columns=["t", "rate"])
        fr[c] = pd.Series(f.rate.values,
                          index=pd.DatetimeIndex(pd.to_datetime(f.t, unit="ms", utc=True)).floor("h")).sort_index()
    return asof, tvl, kl, fr


# ---------------------------------------------------------------- 戦略
def score(tv, k, d, L):
    """銘柄の V (シグナル日 d)。対象外なら None。"""
    a = d - L * DAY
    if d not in tv.index or a not in tv.index or d not in k.index or a not in k.index:
        return None
    t0, t1 = tv.at[a], tv.at[d]
    if not (t0 > 0 and t1 > 0):
        return None
    return math.log(t1 / t0) - math.log(k.at[d, "close"] / k.at[a, "close"])


def run(tvl, kl, fr, L):
    weeks = []
    for t in pd.date_range(FIRST_T, LAST_T, freq="W-TUE"):
        d, x = t - DAY, t + 7 * DAY
        sc = {}
        for c in CHAINS:
            k = kl[c]
            if t not in k.index or x not in k.index:
                continue
            v = score(tvl[c], k, d, L)
            if v is not None:
                sc[c] = v
        if len(sc) < MIN_COINS:
            weeks.append(dict(t=t, traded=False, w={}))
            continue
        order = sorted(sc, key=lambda c: (-sc[c], c))
        w = {c: W_LEG for c in order[:N_LEG]}
        w.update({c: -W_LEG for c in order[-N_LEG:]})
        price = {c: wi * (kl[c].at[x, "open"] / kl[c].at[t, "open"] - 1) for c, wi in w.items()}
        fund = {c: float(-wi * fr[c][(fr[c].index > t) & (fr[c].index <= x)].sum()) for c, wi in w.items()}
        weeks.append(dict(t=t, traded=True, w=w, price=price, fund=fund))
    while weeks and not weeks[0]["traded"]:
        weeks.pop(0)
    recs = []
    for i, wk in enumerate(weeks):
        if not wk["traded"]:
            recs.append(dict(t=wk["t"], traded=False))
            continue
        prev = weeks[i - 1]["w"] if i > 0 and weeks[i - 1]["traded"] else {}
        nxt = i + 1 < len(weeks) and weeks[i + 1]["traded"]
        w = wk["w"]
        cost = {c: abs(w.get(c, 0.0) - prev.get(c, 0.0)) * cost_of(c) for c in set(prev) | set(w)}
        if not nxt:
            for c, wi in w.items():
                cost[c] += abs(wi) * cost_of(c)
        sign = {c: (np.sign(w[c]) if c in w else np.sign(prev[c])) for c in cost}
        p, f = wk["price"], wk["fund"]
        r = dict(t=wk["t"], traded=True, price=sum(p.values()), fr=sum(f.values()), cost=sum(cost.values()),
                 long_price=sum(v for c, v in p.items() if w[c] > 0), short_price=sum(v for c, v in p.items() if w[c] < 0),
                 long_fr=sum(v for c, v in f.items() if w[c] > 0), short_fr=sum(v for c, v in f.items() if w[c] < 0),
                 long_cost=sum(v for c, v in cost.items() if sign[c] > 0),
                 short_cost=sum(v for c, v in cost.items() if sign[c] < 0),
                 longs=",".join(sorted(c for c in w if w[c] > 0)), shorts=",".join(sorted(c for c in w if w[c] < 0)))
        r["net"] = r["price"] + r["fr"] - r["cost"]
        recs.append(r)
    if not recs:
        return pd.DataFrame(columns=["traded"])
    return pd.DataFrame(recs).set_index("t")


# ---------------------------------------------------------------- 集計
def mdd(r):
    eq = (1 + r).cumprod()
    return float((eq / eq.cummax() - 1).min())


def summary(df):
    tr = df[df.traded]
    x = tr.net.astype(float)
    n = len(x)
    sp = np.array_split(x.values, 5)
    return dict(n=n, mean_bp=x.mean() * 1e4, t=x.mean() / x.std(ddof=1) * math.sqrt(n), win=(x > 0).mean() * 100,
                pmc_bp=(tr.price - tr.cost).mean() * 1e4, price_bp=tr.price.mean() * 1e4,
                fr_bp=tr.fr.mean() * 1e4, cost_bp=tr.cost.mean() * 1e4,
                splits=[s.mean() * 1e4 for s in sp], splits_pos=int(sum(s.mean() > 0 for s in sp)),
                total=((1 + x).prod() - 1) * 100, mdd=mdd(x) * 100, worst=x.min() * 100,
                worst_at=x.idxmin().date(), sharpe=x.mean() / x.std(ddof=1) * math.sqrt(52),
                first=x.index[0].date(), last=x.index[-1].date(), skipped=int((~df.traded).sum()))


def line(tag, L, s):
    return (f"| {L} | {tag} | {s['n']} | {s['mean_bp']:+.2f} | {s['t']:.2f} | {s['win']:.1f}% | {s['pmc_bp']:+.2f} | "
            f"{s['splits_pos']}/5 (" + " / ".join(f"{v:+.1f}" for v in s["splits"]) + f") | {s['total']:+.1f}% | "
            f"{s['mdd']:.1f}% | {s['worst']:+.2f}% ({s['worst_at']}) | {s['sharpe']:.2f} | {s['first']}〜{s['last']} | {s['skipped']} |")


def main():
    asof, tvl, kl, fr = load()
    print(f"TVL as-of (取得日時): {asof}")
    res = {L: run(tvl, kl, fr, L) for L in [BASE_L] + PLATEAU}
    print("\n| L | 区分 | 週数 | 平均ネット (bp/週) | t | 勝率 | 価格 − コスト (bp) | 5 分割 | 合計 | MaxDD | 最悪週 | Sharpe (×√52) | 期間 | 取引しなかった週 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for L, df in res.items():
        print(line("本体" if L == BASE_L else "台地", L, summary(df)))
    base = res[BASE_L]
    tr = base[base.traded]
    x = tr.net.astype(float)
    s = summary(base)
    print(f"\n分解 (bp/週): 価格 {s['price_bp']:+.2f} / FR {s['fr_bp']:+.2f} / コスト {s['cost_bp']:.2f}")
    for leg in ("long", "short"):
        v = [tr[f"{leg}_{k}"].mean() * 1e4 for k in ("price", "fr", "cost")]
        print(f"{leg}: 価格 {v[0]:+.2f} / FR {v[1]:+.2f} / コスト {v[2]:.2f} / ネット {v[0] + v[1] - v[2]:+.2f}")
    print("\n年別:", {y: dict(n=len(g), mean_bp=round(g.net.mean() * 1e4, 2), total=round(((1 + g.net).prod() - 1) * 100, 2))
                      for y, g in tr.groupby(tr.index.year)})
    cnt = {c: (sum(c in v.split(",") for v in tr.longs), sum(c in v.split(",") for v in tr.shorts)) for c in CHAINS}
    print("選ばれた回数 (ロング, ショート):", cnt)

    b = pd.read_csv("data/batch1_returns.csv")
    b = b[b.strategy == "B1-03"]
    b = pd.Series(b.net_return.values, index=pd.to_datetime(b.date, utc=True))
    j = pd.concat({"Z1": x, "B1": b}, axis=1, join="inner")
    print(f"\n重なり B1-03 (共通 {len(j)} 週): 相関 {j.Z1.corr(j.B1):.3f}; MaxDD Z1 {mdd(j.Z1)*100:.2f}% / B1-03 {mdd(j.B1)*100:.2f}% / "
          f"50/50 {mdd(0.5*j.Z1+0.5*j.B1)*100:.2f}% / Z1 50%+現金 {mdd(0.5*j.Z1)*100:.2f}% / B1-03 50%+現金 {mdd(0.5*j.B1)*100:.2f}%")
    e = pd.read_csv("data/f1_equity_BTCUSDT.csv", parse_dates=["date"]).set_index("date").equity.sort_index()
    f = e / e.shift(1).fillna(100_000.0) - 1
    f.index = f.index.tz_localize("UTC")
    fw = pd.Series({t: (1 + f[(f.index >= t) & (f.index < t + 7 * DAY)]).prod() - 1 for t in x.index})
    j = pd.concat({"Z1": x, "F1": fw}, axis=1, join="inner")
    print(f"重なり F1 BTC (共通 {len(j)} 週): 相関 {j.Z1.corr(j.F1):.3f}; MaxDD Z1 {mdd(j.Z1)*100:.2f}% / F1 {mdd(j.F1)*100:.2f}% / "
          f"50/50 {mdd(0.5*j.Z1+0.5*j.F1)*100:.2f}% / Z1 50%+現金 {mdd(0.5*j.Z1)*100:.2f}% / F1 50%+現金 {mdd(0.5*j.F1)*100:.2f}%")
    base.to_csv(sys.argv[1] if len(sys.argv) > 1 else "results/Z1-weeks.csv")
    for L in PLATEAU:  # T-015 手順 1: 台地の週次記録も保存する (計算は変えない)
        res[L].to_csv(f"results/Z1-weeks-L{L}.csv")


if __name__ == "__main__":
    main()
