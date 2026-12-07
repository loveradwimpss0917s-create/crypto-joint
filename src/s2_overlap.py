"""【Claude】T-028 S2: F1 BTC (FR キャリー) と B1-03 (週次 XS モメンタム) の組み合わせの試算。

方法は Issue #57 (2026-12-07 12:16 UTC のコメント) で計算前に固定。データの取得はせず、
リポジトリの監査済み系列だけを使う。
- B1-03: data/batch1_returns.csv の strategy=B1-03 の週次 net_return (火曜起点)
- F1 BTC: data/f1_equity_BTCUSDT.csv の日次リターン (初日の分母 100,000) を [火曜, 翌火曜) で複利
- B1-03 の比率 w = 1.0 / 0.75 / 0.5 / 0.25 / 0、残りを F1 (毎週リバランス)。比較用に B1-03 w + 現金
- 月次は週の開始日の月で複利。標準誤差は ddof=1 / √月数

実行: python3 -I src/s2_overlap.py   (リポジトリの最上位で)
"""
import numpy as np
import pandas as pd

WEIGHTS = [1.0, 0.75, 0.5, 0.25, 0.0]
B103_MONTHLY = 0.0216
MDD_LIMIT = -0.30
TARGET_JPY = 50_000
DAY = pd.Timedelta(days=1)


def mdd(eq):
    eq = pd.concat([pd.Series([1.0]), eq.reset_index(drop=True)])
    return float((eq / eq.cummax() - 1).min())


def load():
    b = pd.read_csv("data/batch1_returns.csv")
    b = b[b.strategy == "B1-03"]
    b = pd.Series(b.net_return.values, index=pd.to_datetime(b.date, utc=True)).sort_index()
    e = pd.read_csv("data/f1_equity_BTCUSDT.csv", parse_dates=["date"]).set_index("date").equity.sort_index()
    f = e / e.shift(1).fillna(100_000.0) - 1
    f.index = f.index.tz_localize("UTC")
    fw = pd.Series({w: (1 + f[(f.index >= w) & (f.index < w + 7 * DAY)]).prod() - 1
                    for w in b.index if w >= f.index[0] and w + 7 * DAY <= f.index[-1] + DAY})
    j = pd.concat({"B": b, "F": fw}, axis=1, join="inner").dropna()
    return j


def stats(r):
    m = (1 + r).groupby(r.index.tz_convert(None).to_period("M")).prod() - 1
    eq = (1 + r).cumprod()
    mean, se = m.mean(), m.std(ddof=1) / np.sqrt(len(m))
    return {"total": eq.iloc[-1] - 1, "mdd": mdd(eq), "worst_w": r.min(), "worst_w_at": r.idxmin().date(),
            "m_mean": mean, "m_se": se, "m_med": m.median(), "m_worst": m.min(), "months": len(m)}


def cap(x):
    return f"約 {TARGET_JPY / x / 10_000:,.0f} 万円" if x > 0 else "算出不能"


def main():
    j = load()
    print(f"共通の週: {len(j)} ({j.index[0].date()}〜{j.index[-1].date()})")
    print(f"週次の相関 (B1-03, F1): {j.B.corr(j.F):.3f}")
    print("\n| 区分 | B1-03 の比率 | 残り | 合計 | MaxDD | 最悪の週 | 月次平均 (SE) | 平均 − SE | 月次中央値 | 最悪の月 | 前進の条件 | 原資 (平均) | 原資 (中央値) |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for w in WEIGHTS:
        for other, r in (("F1", w * j.B + (1 - w) * j.F), ("現金", w * j.B)):
            if other == "現金" and w in (1.0, 0.0):
                continue
            s = stats(r)
            ok = (s["m_mean"] - s["m_se"] >= B103_MONTHLY) and (s["mdd"] >= MDD_LIMIT)
            print(f"| {'組み合わせ' if other == 'F1' else '比較'} | {w:.2f} | {other} {1 - w:.2f} | {s['total'] * 100:+.1f}% | "
                  f"{s['mdd'] * 100:.1f}% | {s['worst_w'] * 100:+.2f}% ({s['worst_w_at']}) | "
                  f"{s['m_mean'] * 100:+.2f}% ({s['m_se'] * 100:.2f}) | {(s['m_mean'] - s['m_se']) * 100:+.2f}% | "
                  f"{s['m_med'] * 100:+.2f}% | {s['m_worst'] * 100:+.2f}% | {'○' if ok else '×'} | "
                  f"{cap(s['m_mean'])} | {cap(s['m_med'])} |")
    print(f"\n月数: {stats(j.B)['months']}")


if __name__ == "__main__":
    main()
