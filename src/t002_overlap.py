"""T-002: B1-03 x D5-A correlation and 50/50 combined MaxDD.

Method (fixed before computing, see results/T-002-result.md):
- Common grid = B1-03 weekly holding windows (Tue open -> next Tue open).
- B1-03: net_return of strategy=B1-03 rows as-is (228 weeks).
- D5-A: provided daily series strategy=D5A-portfolio; rows dated T..T+6
  are compounded into the B1-03 week starting T.
- 50/50: weekly rebalanced, r = 0.5*r_B + 0.5*r_D.
No backtest re-run, no parameter search, no sealed-period data.
"""
import sys
import numpy as np
import pandas as pd

B_PATH, D_PATH = "data/batch1_returns.csv", "data/d5a_returns.csv"


def mdd(r):
    eq = (1 + r).cumprod()
    dd = eq / eq.cummax() - 1
    return dd.min(), dd.idxmin()


def stats(name, r):
    lo, at = mdd(r)
    return (f"| {name} | {len(r)} | {r.mean()*1e4:+.1f} | {(r > 0).mean()*100:.1f}% | "
            f"{((1 + r).prod() - 1)*100:+.1f}% | {r.mean()/r.std()*np.sqrt(52):.2f} | "
            f"{lo*100:.2f}% ({at.date()}) | {r.min()*100:+.2f}% ({r.idxmin().date()}) |")


def main():
    b = pd.read_csv(B_PATH, parse_dates=["date"])
    b = b[b.strategy == "B1-03"].set_index("date").net_return.sort_index()
    d = pd.read_csv(D_PATH, parse_dates=["date"])
    dd = d[d.strategy == "D5A-portfolio"].set_index("date").net_return.sort_index()
    trades = d[d.strategy == "D5A-basis-mean-reversion"]

    # sanity: reproduce documented figures
    print("D5-A daily total %+.2f%%, MaxDD %.2f%%" % (((1 + dd).prod() - 1) * 100, mdd(dd)[0] * 100))
    assert dd.index.to_series().diff().dropna().eq(pd.Timedelta("1D")).all()

    weeks = []
    for t in b.index:
        w = dd[(dd.index >= t) & (dd.index < t + pd.Timedelta("7D"))]
        assert len(w) == 7, t
        weeks.append(((1 + w).prod() - 1, (w != 0).any()))
    dw = pd.Series([x[0] for x in weeks], index=b.index)
    active = pd.Series([x[1] for x in weeks], index=b.index)
    combo = 0.5 * b + 0.5 * dw
    half_b = 0.5 * b  # de-leverage reference (D5-A replaced by cash)

    print("\n| 系列 | 週数 | 平均ネット(bp/週) | 勝率(週) | 合計(複利) | Sharpe(週×√52) | MaxDD (谷の週) | 最悪週 |")
    print("|---|---|---|---|---|---|---|---|")
    for n, r in [("B1-03", b), ("D5-A (週次集約)", dw), ("50/50 合算", combo), ("参考: B1-03 50% + 現金 50%", half_b)]:
        print(stats(n, r))

    print("\nPearson 全期間 n=%d: %.3f" % (len(b), b.corr(dw)))
    print("Spearman 全期間: %.3f" % b.rank().corr(dw.rank()))
    a = active
    print("D5-A 稼働週 n=%d: Pearson %.3f" % (a.sum(), b[a].corr(dw[a])))
    cut = pd.Timestamp("2022-09-20", tz="UTC")
    print("2020-02-11..2022-09-13 n=%d: Pearson %.3f" % ((b.index < cut).sum(), b[b.index < cut].corr(dw[b.index < cut])))
    print("2022-09-20 以降 n=%d: D5-A 週次リターンの非ゼロ数 %d" % ((b.index >= cut).sum(), (dw[b.index >= cut] != 0).sum()))
    print("D5-A 取引 n=%d, 取引期間 %s .. %s" % (len(trades), trades.entry_date.min()[:10], trades.exit_date.max()[:10]))

    # drawdown overlap: was D5-A active during the combo's worst drawdown?
    eq = (1 + combo).cumprod()
    trough = (eq / eq.cummax() - 1).idxmin()
    peak = eq[:trough].idxmax()
    seg = (b.index >= peak) & (b.index <= trough)
    print("合算 MaxDD 区間: %s .. %s (%d週), D5-A 稼働週 %d, 区間内 D5-A 合計 %+.2f%%, B1-03 合計 %+.2f%%" % (
        peak.date(), trough.date(), seg.sum(), active[seg].sum(),
        ((1 + dw[seg]).prod() - 1) * 100, ((1 + b[seg]).prod() - 1) * 100))
    print("週次 std: B1-03 %.4f, D5-A %.4f (比 %.1f倍)" % (b.std(), dw.std(), b.std() / dw.std()))


if __name__ == "__main__":
    sys.exit(main())
