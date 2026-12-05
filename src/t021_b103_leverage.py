"""【Claude】T-021 (Issue #39): L3 — B1-03 のレバレッジ化の測定 (2 倍・3 倍、ロスカットを再現)。

事前登録: tasks/T-021.md (このファイルが事前登録を兼ねる)。判定の前提: results/T-019-verdict.md §4。
シグナルの再判定ではない。B1-03 本体 (L=30、2020-02-11〜2024-06-18、上位 3 / 下位 3、ドルニュートラル) の
シグナル・銘柄・コスト前提をそのまま使い、グロスを資本の λ 倍 (λ = 1 / 2 / 3) にする。

モデル (tasks/T-021.md の固定条件を実装したもの):
- 各週、各脚の比率 w = ±λ/6 (グロス λ)。脚ごとの分離マージンで、証拠金 = |w| ÷ λ = 1/6、レバレッジ = λ。
- ロスカット価格: ロング = 建値 × (1 − 1/λ + MMR)、ショート = 建値 × (1 + 1/λ − MMR)。建値は火曜の始値。
- 判定: 1 分足の高値・安値で、火曜 00:00〜翌週火曜 00:00 の間に到達したか。
  日足の高値・安値は、その日の 1 分足の高値・安値の最大・最小と同じ値なので、日足で到達しうる日を絞り込み、
  その日の 1 分足 (月次ファイル) で、最初に到達した分を特定する。
- ロスカットした脚: その週の損益 = −証拠金 (1/6) − 清算手数料 × 名目 (λ/6)。
  資金調達はその証拠金の中で精算されたものとし、別に計上しない。その週の残りは建て直さない。
  翌週の入れ替えコストは、その脚の比率を 0 として計算する。
- それ以外の計算 (価格・FR の期間・入れ替えコスト・最後の週の手仕舞いコストを計上しないこと) は、
  B1-03 本体 (src/t012_b103_plateau.py、T-012 で 228 週一致を確認済み) と同じ。
- 口座は週次で複利。評価額が 0 以下になったら、その時点で破綻として以後は取引しない。
- 日次の評価額 (診断): 週の中の各日の終値で、各脚の含み損益を評価する (FR は週末に一括)。MaxDD を週次と日次の両方で出す。

維持証拠金率 (MMR)・清算手数料は BingX の公開値を、取得日つきで下の定数に転記する (T-019 判定 §5)。
未転記 (None) のままでは本番の実行 (λ = 2 / 3) を始めずにエラー終了する。

実行:
  python3 -I src/t021_b103_leverage.py <キャッシュ用ディレクトリ> --repro   # 本体の再現 (λ=1、ロスカットなし) だけ
  python3 -I src/t021_b103_leverage.py <キャッシュ用ディレクトリ>           # 本番 (λ = 1 / 2 / 3)
封印: 取得する月は 2024-06 まで。2024-07-01 以降の行が 1 つでもあればエラー終了する。
"""
import csv
import http.client
import io
import math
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

# ---- BingX の公開値 (固定時に転記。転記した値は後で変えない) ----
# 出典: もちが BingX 公式の維持証拠金率表で確認し Issue #39 に転記した値 (取得日 2026-12-06)、
#       https://bingx.com/en/tradeInfo/perpetual/maintenance-margin-ratio/{銘柄}-USDT 。第 1 段階、維持証拠金額は全銘柄 0。
#       清算手数料は taker 0.05% (Issue #40 のもちの補完情報、取得日 2026-12-06)。
MMR_SOURCE = "BingX 公式 維持証拠金率表 第 1 段階 (取得日 2026-12-06、Issue #39 もち転記)"
MMR = {"BTC": 0.0010, "ETH": 0.0017, "SOL": 0.0017, "BNB": 0.0025, "XRP": 0.0017, "ADA": 0.0017,
       "DOGE": 0.0017, "LINK": 0.0017, "AVAX": 0.0025, "DOT": 0.0017, "LTC": 0.0025, "BCH": 0.0025,
       "ETC": 0.006333, "TRX": 0.0025, "XLM": 0.0017,
       "EOS": 0.006333,  # 公式表なし (BingX 無期限先物に上場なし)。もちの指定で表の最大値を保守的に代用 (結果に明記)
       "ATOM": 0.006333, "NEAR": 0.0025, "UNI": 0.0025, "FIL": 0.0063}
MMR_DEFAULT = None       # 全 20 銘柄を個別に転記したので使わない
LIQ_FEE = 0.0005         # 清算手数料 = taker 0.05%

COINS = ["BTC", "ETH", "BNB", "XRP", "ADA", "DOGE", "SOL", "LINK", "AVAX", "DOT", "LTC",
         "BCH", "ETC", "TRX", "XLM", "EOS", "ATOM", "NEAR", "UNI", "FIL"]
MAJORS = {"BTC", "ETH", "SOL"}  # B1-03 本体と同じ (T-012 §0-4)
L, N_LEG, MIN_COINS = 30, 3, 6
LEVERAGES = [1, 2, 3]
FIRST, LAST = pd.Timestamp("2020-02-11", tz="UTC"), pd.Timestamp("2024-06-18", tz="UTC")
SEAL_MS = int(datetime(2024, 7, 1, tzinfo=timezone.utc).timestamp() * 1000)
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision/data/futures/um/monthly"
URL = {"1d": S3 + "/klines/{s}/1d/{s}-1d-{y}-{m:02d}.zip",
       "1m": S3 + "/klines/{s}/1m/{s}-1m-{y}-{m:02d}.zip",
       "fr": S3 + "/fundingRate/{s}/{s}-fundingRate-{y}-{m:02d}.zip"}
DAY = pd.Timedelta("1D")
TARGET_JPY = 100_000


def cost_of(c):
    return 0.0008 if c in MAJORS else 0.0010


def fetch(url):
    for attempt in range(5):
        try:
            return urllib.request.urlopen(url, timeout=180).read()
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)


def month_rows(kind, sym, y, m, cache):
    if (y, m) > (2024, 6):
        raise RuntimeError("封印ガード: 2024-07 以降の月は取得しない")
    p = os.path.join(cache, "t021", kind, sym, f"{y}-{m:02d}.pkl")
    if os.path.exists(p):
        with open(p, "rb") as f:
            return pickle.load(f)
    try:
        raw = fetch(URL[kind].format(s=sym, y=y, m=m))
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        rows = []
    else:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            text = z.read(z.namelist()[0]).decode()
        rows = [r for r in csv.reader(io.StringIO(text)) if r and r[0].isdigit()]
        for r in rows:
            if int(r[0]) >= SEAL_MS:
                raise RuntimeError(f"{kind} {sym}: 2024-07-01 以降の行 — 封印ガード")
        if kind == "1m":
            rows = [(int(r[0]), float(r[2]), float(r[3])) for r in rows]
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        pickle.dump(rows, f)
    return rows


def months():
    y, m = 2019, 12
    while (y, m) <= (2024, 6):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def load(cache):
    kl, fr = {}, {}
    for c in COINS:
        s = c + "USDT"
        r = [x for (y, m) in months() for x in month_rows("1d", s, y, m, cache)]
        k = pd.DataFrame({"open": [float(x[1]) for x in r], "high": [float(x[2]) for x in r],
                          "low": [float(x[3]) for x in r], "close": [float(x[4]) for x in r]},
                         index=pd.to_datetime([int(x[0]) for x in r], unit="ms", utc=True))
        kl[c] = k[~k.index.duplicated()].sort_index()
        f = [x for (y, m) in months() for x in month_rows("fr", s, y, m, cache)]
        fr[c] = pd.Series([float(x[-1]) for x in f],
                          index=pd.to_datetime([int(x[0]) for x in f], unit="ms", utc=True)).sort_index()
    return kl, fr


# ---------------------------------------------------------------- シグナル (B1-03 本体と同じ)
def signals(kl):
    """火曜 t ごとの比率 (グロス 1、±1/6)。対象 6 銘柄未満の週は {} (建玉なし)。"""
    out = []
    for t in pd.date_range(FIRST, LAST, freq="W-TUE"):
        d, x = t - DAY, t + 7 * DAY
        sc = {c: k.at[d, "close"] / k.at[d - L * DAY, "close"] - 1
              for c, k in kl.items() if all(z in k.index for z in (d, d - L * DAY, t, x))}
        if len(sc) < MIN_COINS:
            out.append((t, {}))
            continue
        order = sorted(sc, key=lambda c: (-sc[c], c))
        w = {c: 1 / 6 for c in order[:N_LEG]}
        w.update({c: -1 / 6 for c in order[-N_LEG:]})
        out.append((t, w))
    return out


# ---------------------------------------------------------------- ロスカット
def liq_price(p0, side, lev, mmr):
    return p0 * (1 - 1 / lev + mmr) if side > 0 else p0 * (1 + 1 / lev - mmr)


def first_hit_minute(c, side, px, day, cache):
    """day (UTC の日) の 1 分足で、最初にロスカット価格 px に届いた分。届かなければ None。"""
    rows = month_rows("1m", c + "USDT", day.year, day.month, cache)
    lo, hi = int(day.timestamp() * 1000), int((day + DAY).timestamp() * 1000)
    for ts, h, low in rows:
        if lo <= ts < hi and ((side > 0 and low <= px) or (side < 0 and h >= px)):
            return pd.Timestamp(ts, unit="ms", tz="UTC")
    return None


def run(kl, fr, sig, lev, liquidation, cache):
    weeks, events, daily = [], [], []
    prev, eq = {}, 1.0
    for i, (t, w0) in enumerate(sig):
        if eq <= 0:
            break
        if not w0:
            prev = {}  # 建玉なしの週の次は、本体と同じく前の比率を 0 とする
            continue
        x = t + 7 * DAY
        w = {c: lev * v for c, v in w0.items()}
        price = fund = liq_loss = 0.0
        alive = {}
        path = pd.Series(0.0, index=pd.date_range(t, x - DAY, freq="D"))
        for c, wi in w.items():
            k = kl[c]
            p0, p1 = k.at[t, "open"], k.at[x, "open"]
            side = 1 if wi > 0 else -1
            hit = None
            if liquidation:
                mmr = MMR.get(c, MMR_DEFAULT)
                px = liq_price(p0, side, lev, mmr)
                days = k.loc[t:x - DAY]
                cand = days.index[(days.low <= px) if side > 0 else (days.high >= px)]
                for day in cand:
                    hit = first_hit_minute(c, side, px, day, cache)
                    if hit is not None:
                        break
                    raise RuntimeError(f"{c} {day.date()}: 日足では到達、1 分足では未到達 — データ不整合")
            if hit is not None:
                loss = abs(wi) / lev + LIQ_FEE * abs(wi)
                liq_loss -= loss
                events.append(dict(week=t.date(), coin=c, side="long" if side > 0 else "short", lev=lev,
                                   entry=p0, liq_px=liq_price(p0, side, lev, MMR.get(c, MMR_DEFAULT)), time=hit,
                                   move_to_week_end=(p1 / p0 - 1), loss_of_equity=loss))
                dd = days.index[days.index < hit.floor("D")]
                path[dd] += wi * (k.loc[dd, "close"] / p0 - 1)
                path[path.index >= hit.floor("D")] -= loss
                continue
            alive[c] = wi
            price += wi * (p1 / p0 - 1)
            fund += float(-wi * fr[c][(fr[c].index > t) & (fr[c].index <= x)].sum())
            cl = k.loc[t:x - DAY, "close"]
            path[cl.index] += wi * (cl / p0 - 1)
        cost = sum(abs(w.get(c, 0.0) - prev.get(c, 0.0)) * cost_of(c) for c in set(prev) | set(w))
        net = price + fund + liq_loss - cost
        for day, v in path.items():
            daily.append((day + DAY, eq * (1 + v - cost)))  # 各日の終値時点の評価額 (FR は週末に一括)
        eq *= 1 + net
        weeks.append(dict(date=t, price=price, fund=fund, liq=liq_loss, cost=cost, net=net, equity=eq,
                          n_liq=len(w) - len(alive)))
        prev = alive
    wk = pd.DataFrame(weeks).set_index("date")
    dy = pd.Series(dict(daily)).sort_index()
    return wk, pd.DataFrame(events), dy


# ---------------------------------------------------------------- 集計
def mdd_from_equity(e):
    e = pd.concat([pd.Series([1.0]), e.reset_index(drop=True)])
    return float((e / e.cummax() - 1).min())


def monthly(wk):
    """週の終わり (翌週火曜) の評価額で月末をとる。"""
    e = wk.equity.copy()
    e.index = e.index + 7 * DAY
    m = e.resample("ME").last().dropna()
    m = pd.concat([pd.Series([1.0], index=[m.index[0] - pd.offsets.MonthEnd(1)]), m])
    return m.pct_change().dropna()


def report(lev, wk, ev, dy):
    x = wk.net
    n = len(x)
    mr = monthly(wk)
    med = float(mr.median())
    sp = np.array_split(x.values, 5)
    print(f"\n### λ = {lev} 倍")
    print(f"- 週数 {n}、平均ネット {x.mean()*1e4:+.2f} bp/週、t {x.mean()/x.std(ddof=1)*math.sqrt(n):.2f}、勝率 {(x>0).mean()*100:.1f}%、"
          f"Sharpe (×√52) {x.mean()/x.std(ddof=1)*math.sqrt(52):.2f}")
    print(f"- 分解 (bp/週): 価格 {wk.price.mean()*1e4:+.2f} / FR {wk.fund.mean()*1e4:+.2f} / ロスカット {wk.liq.mean()*1e4:+.2f} / "
          f"コスト {wk.cost.mean()*1e4:.2f}; 価格 − コスト {(wk.price - wk.cost).mean()*1e4:+.2f}")
    print(f"- 5 分割: {sum(v.mean() > 0 for v in sp)}/5 (" + " / ".join(f"{v.mean()*1e4:+.1f}" for v in sp) + ")")
    print(f"- 合計 (複利) {(wk.equity.iloc[-1]-1)*100:+.1f}%、MaxDD 週次 {mdd_from_equity(wk.equity)*100:.1f}% / 日次 {mdd_from_equity(dy)*100:.1f}%、"
          f"最悪週 {x.min()*100:+.2f}% ({x.idxmin().date()})")
    print(f"- 月次リターン: 中央値 {med*100:+.2f}%、平均 {mr.mean()*100:+.2f}%、最悪 {mr.min()*100:+.2f}%、プラスの月 {(mr>0).mean()*100:.0f}% ({len(mr)} か月)")
    print(f"- 月 10 万円に必要な原資 (月次中央値ベース、複利なし): " +
          (f"約 {TARGET_JPY/med/1e4:,.0f} 万円" if med > 0 else "中央値が 0 以下のため算出不能"))
    if len(ev):
        print(f"- ロスカット {len(ev)} 件 (ロング {int((ev.side=='long').sum())} / ショート {int((ev.side=='short').sum())})。最初: "
              f"{ev.iloc[0].week} の週、{ev.iloc[0].coin} {ev.iloc[0].side}、{ev.iloc[0].time}")
        print("  " + ev.to_string(index=False).replace("\n", "\n  "))
    else:
        print("- ロスカット 0 件")
    if wk.equity.iloc[-1] <= 0:
        print(f"- 破綻: {wk.index[-1].date()} の週に評価額が 0 以下")


def check_repro(wk):
    ref = pd.read_csv("data/batch1_returns.csv")
    ref = ref[ref.strategy == "B1-03"].copy()
    ref.index = pd.to_datetime(ref.date, utc=True)
    j = wk.join(ref[["price_ret", "funding_ret", "cost", "net_return"]], how="outer", rsuffix="_ref")
    b = j.dropna()
    return dict(n_mine=len(wk), n_ref=len(ref), n_both=len(b),
                price=float((b.price - b.price_ret).abs().max()), fund=float((b.fund - b.funding_ret).abs().max()),
                cost=float((b.cost - b.cost_ref).abs().max()), net=float((b.net - b.net_return).abs().max()))


def main():
    cache = sys.argv[1]
    kl, fr = load(cache)
    sig = signals(kl)
    base, _, _ = run(kl, fr, sig, 1, False, cache)
    print("## 本体の再現 (λ = 1、ロスカットなし) と data/batch1_returns.csv の差の最大値")
    for k, v in check_repro(base).items():
        print(f"- {k}: {v}")
    if "--repro" in sys.argv:
        return
    if MMR_SOURCE is None or LIQ_FEE is None or (MMR_DEFAULT is None and set(MMR) != set(COINS)):
        raise SystemExit("BingX の維持証拠金率・清算手数料が未転記 — 本番は実行しない")
    print(f"\n維持証拠金率の出典: {MMR_SOURCE}; 清算手数料 {LIQ_FEE}")
    print("EOS は公式表に値がないため、表の最大値 0.6333% を代用 (もちの指定)")
    out = {}
    for lev in LEVERAGES:
        wk, ev, dy = run(kl, fr, sig, lev, True, cache)
        report(lev, wk, ev, dy)
        out[f"lev{lev}"] = wk
        wk.to_csv(f"results/T-021-B103-lev{lev}-weeks.csv")
        if len(ev):
            ev.to_csv(f"results/T-021-B103-lev{lev}-liquidations.csv", index=False)
    print("\n比較の基準 (Issue #37 §0 (b)): F1 約 2,770 万円 (中央値 +0.36%、MaxDD −1.3%)、B1-03 (λ=1) 約 304 万円 (中央値 +3.29%、MaxDD −32.4%)")


if __name__ == "__main__":
    main()
