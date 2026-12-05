"""【Claude】T-012: B1-03 の台地確認 (±20%) (Issue #25)。

B1-03 (docs/B1-03.md) を Binance 公開データから再構築し、
  1. 本体 (L=30) が data/batch1_returns.csv の B1-03 週次記録と一致することを確認し、
  2. ルックバック L を 24 / 36 日に変えた 2 通りを、他の条件は同一で実行する。
期間は B1-03 の元の評価期間 (火曜 2020-02-11〜2024-06-18)。パラメーターの変更・採用はしない。
2024-07-01 以降の行が 1 つでもあればエラー終了する (封印ガード)。

実行: python3 -I src/t012_b103_plateau.py [キャッシュ用ディレクトリ]
"""
import csv
import http.client
import io
import os
import pickle
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone

import numpy as np
import pandas as pd

COINS = ["BTC", "ETH", "BNB", "XRP", "ADA", "DOGE", "SOL", "LINK", "AVAX", "DOT", "LTC",
         "BCH", "ETC", "TRX", "XLM", "EOS", "ATOM", "NEAR", "UNI", "FIL"]
# スリッページ 0.03% (majors) とする銘柄。元の B1-03 記録 (data/batch1_returns.csv) は BTC・ETH・SOL を
# majors として計算されている (この集合でだけ、228 週のコストが完全に一致する)。本体と同一条件にするため、そのまま使う。
MAJORS = {"BTC", "ETH", "SOL"}
BASE_L, PLATEAU = 30, [24, 36]
N_LEG, MIN_COINS = 3, 6
FIRST, LAST = pd.Timestamp("2020-02-11", tz="UTC"), pd.Timestamp("2024-06-18", tz="UTC")
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/futures/um/monthly"
KL_URL = S3 + "/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip"
FR_URL = S3 + "/fundingRate/{s}/{s}-fundingRate-{y}-{m:02d}.zip"
DAY = pd.Timedelta("1D")


def cost_of(coin):
    return 0.0008 if coin in MAJORS else 0.0010


def months():
    y, m = 2019, 12
    while (y, m) <= (2024, 6):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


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


def load(cache=None):
    if cache and os.path.exists(os.path.join(cache, "b103.pkl")):
        with open(os.path.join(cache, "b103.pkl"), "rb") as f:
            return pickle.load(f)
    kl, fr = {}, {}
    for c in COINS:
        s = c + "USDT"
        k = pd.DataFrame([(int(r[0]), float(r[1]), float(r[4])) for r in rows(KL_URL, s)],
                         columns=["t", "open", "close"])
        k.index = pd.to_datetime(k.t, unit="ms", utc=True)
        kl[c] = k[["open", "close"]].sort_index()
        f = pd.DataFrame([(int(r[0]), float(r[-1])) for r in rows(FR_URL, s)], columns=["t", "rate"])
        fr[c] = pd.Series(f.rate.values, index=pd.to_datetime(f.t, unit="ms", utc=True)).sort_index()
    for d in (kl, fr):
        for v in d.values():
            assert len(v) == 0 or v.index.max() < pd.Timestamp("2024-07-01", tz="UTC")
    if cache:
        os.makedirs(cache, exist_ok=True)
        with open(os.path.join(cache, "b103.pkl"), "wb") as f:
            pickle.dump((kl, fr), f)
    return kl, fr


def run(kl, fr, L):
    """B1-03 の週次記録 (火曜 FIRST〜LAST)。L = モメンタムのルックバック (日)。

    シグナル日 d = 月曜。スコア = close[d] / close[d-L] - 1。
    対象: d と d-L の終値、建てる火曜 t と翌週火曜 t+7 の始値がそろう銘柄。
    上位 3 を +1/6、下位 3 を -1/6。対象が 6 銘柄未満の週は建玉なし。
    コスト = Σ|w_new - w_old| × 片道コスト (前の週の建玉との差)。最後の週の手仕舞いコストは計上しない (元の記録と同じ)。
    FR = 各脚で、決済時刻が (t 00:00, t+7d 00:00] のものについて -w × 率 (元の記録と一致する数え方)。
    """
    weeks = []
    for t in pd.date_range(FIRST, LAST, freq="W-TUE"):
        d, x = t - DAY, t + 7 * DAY
        sc = {}
        for c, k in kl.items():
            if all(z in k.index for z in (d, d - L * DAY, t, x)):
                sc[c] = k.at[d, "close"] / k.at[d - L * DAY, "close"] - 1
        if len(sc) < MIN_COINS:
            weeks.append(dict(t=t, traded=False, w={}))
            continue
        order = sorted(sc, key=lambda c: (-sc[c], c))
        w = {c: 1 / 6 for c in order[:N_LEG]}
        w.update({c: -1 / 6 for c in order[-N_LEG:]})
        price = sum(wi * (kl[c].at[x, "open"] / kl[c].at[t, "open"] - 1) for c, wi in w.items())
        fund = sum(float(-wi * fr[c][(fr[c].index > t) & (fr[c].index <= x)].sum()) for c, wi in w.items())
        weeks.append(dict(t=t, traded=True, w=w, price=price, fund=fund))
    out = []
    for i, wk in enumerate(weeks):
        if not wk["traded"]:
            continue
        prev = weeks[i - 1]["w"] if i > 0 else {}
        cost = sum(abs(wk["w"].get(c, 0.0) - prev.get(c, 0.0)) * cost_of(c) for c in set(prev) | set(wk["w"]))
        out.append(dict(date=wk["t"], price=wk["price"], fund=wk["fund"], cost=cost,
                        net=wk["price"] + wk["fund"] - cost))
    return pd.DataFrame(out).set_index("date")


def mdd(r):
    eq = (1 + r).cumprod()
    return float((eq / eq.cummax() - 1).min())


def summary(r):
    n = len(r)
    net = r.net
    splits = np.array_split(net.values, 5)
    return dict(
        n=n, mean_bp=net.mean() * 1e4, t=net.mean() / net.std(ddof=1) * np.sqrt(n),
        win=(net > 0).mean() * 100, sharpe=net.mean() / net.std(ddof=1) * np.sqrt(52),
        total=((1 + net).prod() - 1) * 100, mdd=mdd(net) * 100,
        worst=net.min() * 100, worst_at=net.idxmin().date(),
        price_bp=r.price.mean() * 1e4, fund_bp=r.fund.mean() * 1e4, cost_bp=r.cost.mean() * 1e4,
        pmc_bp=(r.price - r.cost).mean() * 1e4,
        price_pt=r.price.sum() * 100, fund_pt=r.fund.sum() * 100, cost_pt=-r.cost.sum() * 100,
        splits=[s.mean() * 1e4 for s in splits], splits_pos=sum(s.mean() > 0 for s in splits))


def check_base(base):
    """本体 (L=30) を data/batch1_returns.csv の B1-03 週次記録と突き合わせる。"""
    ref = pd.read_csv("data/batch1_returns.csv")
    ref = ref[ref.strategy == "B1-03"].copy()
    ref.index = pd.to_datetime(ref.date, utc=True)
    j = base.join(ref[["price_ret", "funding_ret", "cost", "net_return"]], how="outer", rsuffix="_ref")
    both = j.dropna()
    return dict(
        n_mine=len(base), n_ref=len(ref), n_both=len(both),
        price=float((both.price - both.price_ret).abs().max()),
        fund=float((both.fund - both.funding_ret).abs().max()),
        cost=float((both.cost - both.cost_ref).abs().max()),
        net=float((both.net - both.net_return).abs().max()),
        corr=float(both.net.corr(both.net_return)))


def md(df):
    cols = [str(c) for c in df.columns]
    lines = ["| | " + " | ".join(cols) + " |", "|---" * (len(cols) + 1) + "|"]
    for i, r in df.iterrows():
        lines.append(f"| {i} | " + " | ".join(f"{v:+.2f}" if pd.notna(v) else "" for v in r) + " |")
    return "\n".join(lines)


def main():
    cache = sys.argv[1] if len(sys.argv) > 1 else None
    kl, fr = load(cache)
    base = run(kl, fr, BASE_L)
    print("## 本体の再現 (data/batch1_returns.csv との差の最大値)")
    for k, v in check_base(base).items():
        print(f"- {k}: {v}")
    res = {L: (base if L == BASE_L else run(kl, fr, L)) for L in [PLATEAU[0], BASE_L, PLATEAU[1]]}
    print("\n| L | 区分 | 週数 | 平均ネット (bp/週) | t | 勝率 | Sharpe (×√52) | 合計 (複利) | MaxDD | 最悪週 | 価格 − コスト (bp) | 5 分割 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for L, r in res.items():
        s = summary(r)
        tag = "本体" if L == BASE_L else "台地"
        print(f"| {L} | {tag} | {s['n']} | {s['mean_bp']:+.2f} | {s['t']:.2f} | {s['win']:.1f}% | {s['sharpe']:.2f} | "
              f"{s['total']:+.1f}% | {s['mdd']:.1f}% | {s['worst']:+.2f}% ({s['worst_at']}) | {s['pmc_bp']:+.2f} | "
              f"{s['splits_pos']}/5 (" + " / ".join(f"{x:+.1f}" for x in s["splits"]) + ") |")
    print("\n| L | 価格 (bp/週) | FR (bp/週) | コスト (bp/週) | 価格 (pt, 算術和) | FR (pt) | コスト (pt) |")
    print("|---|---|---|---|---|---|---|")
    for L, r in res.items():
        s = summary(r)
        print(f"| {L} | {s['price_bp']:+.2f} | {s['fund_bp']:+.2f} | {s['cost_bp']:.2f} | "
              f"{s['price_pt']:+.1f} | {s['fund_pt']:+.1f} | {s['cost_pt']:.1f} |")
    yr = pd.DataFrame({L: r.net.groupby(r.index.year).mean() * 1e4 for L, r in res.items()})
    print("\n年別の平均ネット (bp/週)\n")
    print(md(yr))
    c = pd.DataFrame({L: r.net for L, r in res.items()}).dropna()
    print("\n週次ネットの相関 (本体と台地)\n")
    print(md(c.corr()))
    out = pd.concat({f"L{L}": r for L, r in res.items()}, axis=1)
    out.to_csv("results/T-012-B103-plateau-weeks.csv")


if __name__ == "__main__":
    main()
