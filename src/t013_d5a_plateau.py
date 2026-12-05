"""【Claude】T-013: D5-A の台地確認 (±20%) (Issue #26)。

D5-A (docs/D5-A.md) を Binance 公開データ (現物・USDT-M 永久先物の日足、資金調達率) から再構築し、
  1. 本体 (進入 0.15% / 退出 0.03%) が data/d5a_returns.csv の取引記録 32 件と一致することを確認し、
  2. 進入 0.12% / 0.18%、退出 0.024% / 0.036% を 1 つずつ動かした 4 通りを、他の条件は同一で実行する。
期間は D5-A の元の評価期間 (2020-01-01〜2024-06-30)。パラメーターの変更・採用はしない。
2024-07-01 以降の行が 1 つでもあればエラー終了する (封印ガード)。

実行: python3 -I src/t013_d5a_plateau.py [キャッシュ用ディレクトリ]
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

SYMS = ["BTCUSDT", "ETHUSDT"]
BASE = (0.0015, 0.0003)
VARIANTS = [(0.0012, 0.0003), (0.0018, 0.0003), (0.0015, 0.00024), (0.0015, 0.00036)]
MAX_HOLD = 30
COST = 0.0032  # 2 脚 × 往復 × (taker 0.05% + スリッページ 0.03%)
END = pd.Timestamp("2024-06-30", tz="UTC")
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data"
URLS = {
    "spot": S3 + "/spot/monthly/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip",
    "fut": S3 + "/futures/um/monthly/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip",
    "fr": S3 + "/futures/um/monthly/fundingRate/{s}/{s}-fundingRate-{y}-{m:02d}.zip",
}
DAY = pd.Timedelta("1D")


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
    p = os.path.join(cache, "d5a.pkl") if cache else None
    if p and os.path.exists(p):
        with open(p, "rb") as f:
            return pickle.load(f)
    data = {}
    for s in SYMS:
        d = {}
        for kind in ("spot", "fut"):
            k = pd.DataFrame([(int(r[0]), float(r[1]), float(r[4])) for r in rows(URLS[kind], s)],
                             columns=["t", "open", "close"])
            k.index = pd.to_datetime(k.t, unit="ms", utc=True)
            d[kind] = k[["open", "close"]].sort_index()
        f = pd.DataFrame([(int(r[0]), float(r[-1])) for r in rows(URLS["fr"], s)], columns=["t", "rate"])
        d["fr"] = pd.Series(f.rate.values, index=pd.to_datetime(f.t, unit="ms", utc=True)).sort_index()
        data[s] = d
    if p:
        os.makedirs(cache, exist_ok=True)
        with open(p, "wb") as f:
            pickle.dump(data, f)
    return data


def run(data, enter, exit_, start=pd.Timestamp("2020-01-01", tz="UTC")):
    """取引記録。シグナル日 s の終値ベーシス b = (先物終値 - 現物終値) / 現物終値。

    進入: |b| ≥ enter のとき、翌日 (s+1) の始値でフェード。dir = +1 (b>0: 現物ロング + 先物ショート) / -1。
    退出: 保有中の日 u の終値で |b| ≤ exit_ なら翌日 (u+1) の始値。または進入から MAX_HOLD 日目の始値。
    同時保有は銘柄ごとに 1 つ。退出日の終値で新しいシグナルが出れば、その翌日に進入できる。
    価格 = dir × (現物リターン - 先物リターン)、各脚の名目 1。
    FR = dir × Σ 率 (先物脚、決済時刻が (進入 00:00, 退出 00:00] のもの)。元の D5-A 記録と一致する数え方。
         決済時刻はファイルの値 (ミリ秒のずれを含む) をそのまま使う。切り捨てると元の記録と一致しない。コスト = 0.32%/取引。
    手仕舞いが END を越える取引は数えない (評価期間内で完結するものだけ)。
    """
    out = []
    for s, d in data.items():
        sp, fu, fr = d["spot"], d["fut"], d["fr"]
        days = sp.index.intersection(fu.index)
        days = days[(days >= start) & (days <= END)]
        b = (fu.close.reindex(days) - sp.close.reindex(days)) / sp.close.reindex(days)
        i, n, skipped = 0, len(days), 0
        while i < n - 1:
            if abs(b.iloc[i]) < enter:
                i += 1
                continue
            direction = 1.0 if b.iloc[i] > 0 else -1.0
            e = i + 1
            x = None
            for j in range(e, n):
                if days[j] - days[e] >= MAX_HOLD * DAY:
                    x = j
                    break
                if abs(b.iloc[j]) <= exit_ and j + 1 < n:
                    x = j + 1
                    break
            if x is None:
                break
            te, tx = days[e], days[x]
            price = direction * ((sp.at[tx, "open"] / sp.at[te, "open"] - 1) - (fu.at[tx, "open"] / fu.at[te, "open"] - 1))
            fund = direction * float(fr[(fr.index > te) & (fr.index <= tx)].sum())
            out.append(dict(symbol=s, signal=days[i], entry=te, exit=tx, basis=b.iloc[i], direction=direction,
                            price=price, fund=fund, cost=COST, net=price + fund - COST,
                            hold=(tx - te).days))
            i = x  # 退出日の終値から再びシグナルを見る
    return pd.DataFrame(out).sort_values(["entry", "symbol"]).reset_index(drop=True)


def check_base(r):
    """本体を data/d5a_returns.csv の取引記録 32 件と突き合わせる。"""
    ref = pd.read_csv("data/d5a_returns.csv")
    ref = ref[ref.period_type == "trade"].copy()
    for c in ("entry_date", "exit_date"):
        ref[c] = pd.to_datetime(ref[c], utc=True)
    m = r.merge(ref, left_on=["symbol", "entry"], right_on=["symbol", "entry_date"], how="outer", indicator=True)
    b = m[m._merge == "both"]
    return dict(n_mine=len(r), n_ref=len(ref), n_both=len(b),
                exit_mismatch=int((b.exit != b.exit_date).sum()),
                price=float((b.price - b.price_ret).abs().max()),
                fund=float((b.fund - b.funding_ret).abs().max()),
                net=float((b.net - b.net_return).abs().max()))


def trade_mdd(r):
    """取引を手仕舞い日の順に並べ、各取引に資金の 50% (銘柄ごとに半分) を充てて複利で積んだ評価額の MaxDD。"""
    eq = (1 + 0.5 * r.sort_values("exit").net.values).cumprod()
    return float((eq / np.maximum.accumulate(eq) - 1).min())


def summary(r):
    n = len(r)
    return dict(n=n, mean_bp=r.net.mean() * 1e4, t=r.net.mean() / r.net.std(ddof=1) * np.sqrt(n),
                win=(r.net > 0).mean() * 100, price_bp=r.price.mean() * 1e4, fund_bp=r.fund.mean() * 1e4,
                cost_bp=r.cost.mean() * 1e4, pmc_bp=(r.price - r.cost).mean() * 1e4,
                fund_share=r.fund.sum() / (r.price + r.fund).sum() * 100,
                worst=r.net.min() * 100, mdd=trade_mdd(r) * 100,
                hold_med=float(r.hold.median()), last=r.entry.max().date(),
                pos_n=int((r.direction > 0).sum()), pos_mean=r.net[r.direction > 0].mean() * 1e4)


def main():
    cache = sys.argv[1] if len(sys.argv) > 1 else None
    data = load(cache)
    base = run(data, *BASE)
    print("## 本体の再現 (data/d5a_returns.csv との差の最大値)")
    for k, v in check_base(base).items():
        print(f"- {k}: {v}")
    cases = [("本体", BASE)] + [("台地", v) for v in VARIANTS]
    res = [(tag, p, base if p == BASE else run(data, *p)) for tag, p in cases]
    print("\n| 進入 | 退出 | 区分 | 件数 | 平均ネット (bp) | t | 勝率 | 価格 (bp) | FR (bp) | コスト (bp) | 価格 − コスト (bp) | FR の取り分 (粗利比) | 最悪取引 | MaxDD (取引順) | 保有中央値 | 最後の進入 | 正ベーシス脚 n / 平均 (bp) |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for tag, (e, x), r in res:
        s = summary(r)
        print(f"| {e*100:.3f}% | {x*100:.3f}% | {tag} | {s['n']} | {s['mean_bp']:+.1f} | {s['t']:.2f} | {s['win']:.1f}% | "
              f"{s['price_bp']:+.1f} | {s['fund_bp']:+.1f} | {s['cost_bp']:.1f} | {s['pmc_bp']:+.1f} | {s['fund_share']:.0f}% | "
              f"{s['worst']:+.2f}% | {s['mdd']:.2f}% | {s['hold_med']:.0f} 日 | {s['last']} | {s['pos_n']} / {s['pos_mean']:+.1f} |")
    out = pd.concat([r.assign(enter=e, exit_th=x) for _, (e, x), r in res])
    out.to_csv("results/T-013-D5A-plateau-trades.csv", index=False)


if __name__ == "__main__":
    main()
