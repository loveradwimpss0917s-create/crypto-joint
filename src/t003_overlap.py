"""T-003: D5-A x F1 (BTC only) correlation and 50/50 combined MaxDD.

Method fixed in results/T-003-result.md section 1 (commit 575473d) before computing.
Inputs: data/d5a_returns.csv (D5A-portfolio), data/f1_equity_BTCUSDT.csv. ETH file not used.
"""
import numpy as np
import pandas as pd

START_CAPITAL = 100_000.0


def mdd(r):
    eq = (1 + r).cumprod()
    dd = eq / eq.cummax() - 1
    trough = dd.idxmin()
    return dd.min(), eq[:trough].idxmax(), trough


def row(name, r):
    lo, pk, tr = mdd(r)
    w = (1 + r).resample("W-SUN").prod() - 1
    return (f"| {name} | {len(r)} | {r.mean()*1e4:+.2f} | {(r > 0).mean()*100:.1f}% | "
            f"{((1 + r).prod() - 1)*100:+.2f}% | {lo*100:.2f}% ({pk.date()}→{tr.date()}) | "
            f"{r.min()*100:+.3f}% ({r.idxmin().date()}) | {w.mean()/w.std()*np.sqrt(52):.2f} |")


def main():
    d = pd.read_csv("data/d5a_returns.csv", parse_dates=["date"])
    rd = d[d.strategy == "D5A-portfolio"].set_index("date").net_return.sort_index()
    rd.index = rd.index.tz_localize(None)
    e = pd.read_csv("data/f1_equity_BTCUSDT.csv", parse_dates=["date"]).set_index("date").equity.sort_index()
    rf = e / e.shift(1).fillna(START_CAPITAL) - 1

    for s in (rd, rf):
        assert s.index.to_series().diff().dropna().eq(pd.Timedelta("1D")).all()
    df = pd.concat({"D5A": rd, "F1": rf}, axis=1, join="inner")
    assert len(df) == len(rd) == len(rf), (len(df), len(rd), len(rf))
    rd, rf = df.D5A, df.F1
    print("共通期間 %s〜%s, %d日" % (df.index[0].date(), df.index[-1].date(), len(df)))
    print("F1 BTC 最終 equity %.0f (元手比 %+.2f%%)" % (e.iloc[-1], (e.iloc[-1] / START_CAPITAL - 1) * 100))

    combo = 0.5 * rd + 0.5 * rf
    print("\n| 系列 | 日数 | 平均ネット(bp/日) | 勝率(日) | 合計(複利) | MaxDD (山→谷) | 最悪日 | 週次Sharpe(√52) |")
    print("|---|---|---|---|---|---|---|---|")
    for n, r in [("D5-A", rd), ("F1 BTC", rf), ("50/50 合算", combo),
                 ("D5-A 50% + 現金 50%", 0.5 * rd), ("F1 50% + 現金 50%", 0.5 * rf)]:
        print(row(n, r))

    act = rd != 0
    wk = (1 + df).resample("W-SUN").prod() - 1
    print("\nPearson 日次 全期間 n=%d: %.3f" % (len(df), rd.corr(rf)))
    print("Pearson 日次 D5-A 稼働日のみ n=%d: %.3f" % (act.sum(), rd[act].corr(rf[act])))
    print("Pearson 週次 n=%d: %.3f" % (len(wk), wk.D5A.corr(wk.F1)))
    print("自己相関(lag1) F1 日次: %.3f" % rf.autocorr(1))
    print("std 日次: D5-A %.5f, F1 %.5f" % (rd.std(), rf.std()))

    lo, pk, tr = mdd(combo)
    seg = (df.index >= pk) & (df.index <= tr)
    print("合算 MaxDD 区間 %s→%s: D5-A %+.3f%% (稼働 %d日), F1 %+.3f%%" % (
        pk.date(), tr.date(), ((1 + rd[seg]).prod() - 1) * 100, act[seg].sum(), ((1 + rf[seg]).prod() - 1) * 100))
    for name, r in (("D5-A", rd), ("F1", rf)):
        lo2, pk2, tr2 = mdd(r)
        s2 = (df.index >= pk2) & (df.index <= tr2)
        other = rf if name == "D5-A" else rd
        print("%s 単体 MaxDD 区間 %s→%s 中の相手側: %+.3f%%" % (name, pk2.date(), tr2.date(), ((1 + other[s2]).prod() - 1) * 100))
    # F1 return on D5-A active vs idle days
    print("F1 平均 bp/日: D5-A 稼働日 %.2f (n=%d), 非稼働日 %.2f (n=%d)" % (
        rf[act].mean() * 1e4, act.sum(), rf[~act].mean() * 1e4, (~act).sum()))
    yr = (1 + df).groupby(df.index.year).prod() - 1
    print("\n年別:\n", (yr * 100).round(2).to_string())


if __name__ == "__main__":
    main()
