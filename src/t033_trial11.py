"""【Claude】T-033: 試行 11 (XS FR 30 日) を探索期間だけで組み直し、利益の中身と頑健性を測る。

ルールと読み方の線は prereg/ の T-033 で固定。封印期間 (2024-07〜) は取得しない。もちの承認後に 1 回だけ実行する。
取得とデータの確認は、監査済みの src/t032_b103_sealed.py の load / check_complete を使う。

実行: python3 -B -I src/t033_trial11.py --run      (引数なしでは何も取得しない)
確認: python3 -B -I src/t033_trial11.py --selftest (合成データだけ。通信なし)
"""
import importlib.util
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
_s = importlib.util.spec_from_file_location("t032", os.path.join(HERE, "t032_b103_sealed.py"))
t032 = importlib.util.module_from_spec(_s)
_s.loader.exec_module(t032)

SLIP = dict(BTC=2e-4, BCH=3e-4, ETC=3e-4, ETH=3e-4, EOS=5e-4, LTC=5e-4, XRP=5e-4, TRX=5e-4, LINK=5e-4, ADA=5e-4, XLM=5e-4)
FEE, N_LEG, LS = 5e-4, 3, (30, 24, 36)      # LS の先頭が本体、残りは台地
FIRST, LAST = pd.Timestamp("2020-03-10", tz="UTC"), pd.Timestamp("2024-06-18", tz="UTC")
DAY = pd.Timedelta("1D")
OUT = os.path.join(HERE, "..", "results", "T-033-trial11")


def run(op, fr, L, first=FIRST, last=LAST):
    """週次と日次の記録を返す。op = 日足の始値 (日 × 銘柄)、fr = 銘柄ごとの FR (時刻は 1 時間単位に切り捨て済み)。

    火曜 t の順位: [t-L 日, t) の FR の平均。低い 3 銘柄を +1/6、高い 3 銘柄を -1/6。t と t+7 の始値がある銘柄だけ。
    損益は週の初めの資金に対する割合。価格は始値どうし、FR は (d, d+1 日] の決済を日 d に入れる。
    コストは前の週の比率との差 × 片道 (手数料 + スリッページ) を最初の日に引く。最後の手仕舞いのコストは含めない。
    """
    filled, prev, weeks, days = op.ffill(), {}, [], []
    for t in pd.date_range(first, last, freq="7D"):
        x = t + 7 * DAY
        sc = {}
        for c, f in fr.items():
            h = f[(f.index >= t - L * DAY) & (f.index < t)]
            if len(h) and f.index[0] <= t - L * DAY and np.isfinite(op.at[t, c]) and np.isfinite(op.at[x, c]):
                sc[c] = h.mean()
        if len(sc) < 2 * N_LEG:
            raise RuntimeError(f"{t.date()}: 対象が {len(sc)} 銘柄しかない")
        order = sorted(sc, key=lambda c: (sc[c], c))
        w = {c: 1 / 6 for c in order[:N_LEG]} | {c: -1 / 6 for c in order[-N_LEG:]}
        cost = sum(abs(w.get(c, 0) - prev.get(c, 0)) * (FEE + SLIP[c]) for c in set(w) | set(prev))
        rows = []
        for i in range(7):
            d = t + i * DAY
            leg = {c: (wi * (filled.at[d + DAY, c] - filled.at[d, c]) / op.at[t, c],
                       -wi * float(fr[c][(fr[c].index > d) & (fr[c].index <= d + DAY)].sum())) for c, wi in w.items()}
            p, f, k = sum(v[0] for v in leg.values()), sum(v[1] for v in leg.values()), cost if i == 0 else 0.0
            top = max(leg, key=lambda c: sum(leg[c]))
            rows.append(dict(date=d, week=t, price=p, fund=f, cost=k, net=p + f - k,
                             top_leg=f"{top} {'買い' if w[top] > 0 else '売り'} {sum(leg[top]):+.2%}"))
        days += rows
        tot = {k: sum(r[k] for r in rows) for k in ("price", "fund", "cost", "net")}
        weeks.append(dict(date=t, **tot, longs=" ".join(order[:N_LEG]), shorts=" ".join(order[-N_LEG:])))
        prev = w
    wk, dy = pd.DataFrame(weeks).set_index("date"), pd.DataFrame(days).set_index("date")
    # 日次の評価額: 週の初めの資金 × (1 + その週の累計)
    start = (1 + wk.net).cumprod().shift(1, fill_value=1.0)
    dy["equity"] = dy.week.map(start) * (1 + dy.groupby("week").net.cumsum())
    dy["ret"] = dy.equity / dy.equity.shift(1, fill_value=1.0) - 1
    return wk, dy


def stats(wk, dy):
    n, r, s = wk.net, dy.ret, dy.ret.sort_values()
    eq = np.r_[1.0, dy.equity.to_numpy()]
    lo, hi = s.index[:10], s.index[-10:]
    return dict(n=len(n), bp=n.mean() * 1e4, t=n.mean() / n.std(ddof=1) * np.sqrt(len(n)), win=(n > 0).mean(),
                total=eq[-1] - 1, mdd=(eq / np.maximum.accumulate(eq) - 1).min(), worst=r.min(), worst_at=r.idxmin().date(),
                price=wk.price.mean() * 1e4, fund=wk.fund.mean() * 1e4, cost=wk.cost.mean() * 1e4,
                splits=[a.mean() * 1e4 for a in np.array_split(n.to_numpy(), 5)], sum=r.sum(),
                top5=s.iloc[-5:].sum() / r.sum(), top10=s.iloc[-10:].sum() / r.sum(),
                trim=r.drop(lo.append(hi)).sum(), hi=hi[::-1])


def reading(m):
    """読み方の線。m = {L: stats}。"""
    b = m[LS[0]]
    c = [b["t"] >= 2.0, all(m[L]["bp"] > 0 for L in LS[1:]), b["trim"] > 0]
    return c, "土台あり" if all(c) else "土台が弱い"


def report(res):
    m = {L: stats(*r) for L, r in res.items()}
    print("| L | 週数 | 平均ネット (bp/週) | t | 勝率 | 合計 (複利) | MaxDD (日次) | 最悪日 | 価格 / FR / コスト (bp/週) | 5 分割 (bp/週) | 上位 5 日 / 10 日の割合 | 上下 10 日ずつ除いた合計 |")
    print("|" + "---|" * 12)
    for L, s in m.items():
        print(f"| {L} | {s['n']} | {s['bp']:+.2f} | {s['t']:.2f} | {s['win']:.1%} | {s['total']:+.1%} | {s['mdd']:.1%} | "
              f"{s['worst']:+.2%} ({s['worst_at']}) | {s['price']:+.1f} / {s['fund']:+.1f} / {-s['cost']:.1f} | "
              + " / ".join(f"{v:+.1f}" for v in s["splits"]) + f" | {s['top5']:.0%} / {s['top10']:.0%} | {s['trim']:+.1%} (全日 {s['sum']:+.1%}) |")
    wk, dy = res[LS[0]]
    print("\n年別の平均ネット (bp/週):", ", ".join(f"{y} {v:+.1f}" for y, v in (wk.net.groupby(wk.index.year).mean() * 1e4).items()))
    print("\n上位 10 日 (本体)\n| 日 | 損益 | 一番稼いだ脚 |\n|---|---|---|")
    for d in m[LS[0]]["hi"]:
        print(f"| {d.date()} | {dy.ret[d]:+.2%} | {dy.top_leg[d]} |")
    c, v = reading(m)
    print(f"\n線: t ≥ 2.0 {c[0]} / 台地が両方プラス {c[1]} / 上下 10 日ずつ除いてもプラス {c[2]} → {v}")


def main():
    if os.path.exists(OUT + "-days.csv"):
        raise SystemExit("結果が既にあるため、実行しない (1 回だけ)")
    t032.t012.COINS = list(SLIP)
    kl, fr = t032.load("2020-01", "2024-06")   # 封印期間の月は含まない
    t032.check_complete(kl, fr, FIRST - max(LS) * DAY, LAST + 7 * DAY)
    op = pd.DataFrame({c: k.open for c, k in kl.items()}).sort_index()
    op = op.reindex(pd.date_range(op.index[0], op.index[-1], freq="D"))
    fr = {c: f.set_axis(f.index.floor("h")) for c, f in fr.items()}
    res = {L: run(op, fr, L) for L in LS}
    pd.concat({f"L{L}": r[0] for L, r in res.items()}, axis=1).to_csv(OUT + "-weeks.csv")
    pd.concat({f"L{L}": r[1] for L, r in res.items()}, axis=1).to_csv(OUT + "-days.csv")
    report(res)


def selftest():
    idx = pd.date_range("2020-01-01", "2020-04-30", freq="D", tz="UTC")
    cs = list(SLIP)
    f_, l_ = pd.Timestamp("2020-03-10", tz="UTC"), pd.Timestamp("2020-03-17", tz="UTC")
    h = pd.date_range(idx[0], idx[-1], freq="8h")
    rate = {c: (i - 5) * 1e-4 for i, c in enumerate(cs)}          # BTC が最低、XLM が最高
    fr = {c: pd.Series(rate[c], index=h) for c in cs}
    op = pd.DataFrame(100.0, index=idx, columns=cs)
    op.loc[f_ + 3 * DAY:, "BTC"] = 112.0                           # 買い脚が +12%
    op.loc[f_ + 9 * DAY:, "XLM"] = 94.0                            # 2 週目に売り脚が −6%
    wk, dy = run(op, fr, 30, f_, l_)
    fund = 21 * sum(abs(rate[c]) for c in cs[:3] + cs[-3:]) / 6
    cost = sum(FEE + SLIP[c] for c in cs[:3] + cs[-3:]) / 6
    ck = lambda name, ok: print("合格" if ok else "不合格", name) or ok
    ok = [ck("向き: 低い 3 を買い、高い 3 を売り", (wk.longs.iloc[0], wk.shorts.iloc[0]) == (" ".join(cs[:3]), " ".join(cs[-3:]))),
          ck("価格の損益が手計算と一致", np.allclose(wk.price, [.12 / 6, .06 / 6])),
          ck("FR の損益が手計算と一致 (週 21 回)", np.allclose(wk.fund, fund)),
          ck("コストは最初の週だけ (比率が変わらないため)", np.allclose(wk.cost, [cost, 0])),
          ck("日次の評価額の終わり = 週次の複利", np.isclose(dy.equity.iloc[-1], (1 + wk.net).prod())),
          ck("+12% の日が正しい日に入り、BTC 買いと出る", dy.ret.idxmax() == f_ + 2 * DAY and dy.top_leg[f_ + 2 * DAY].startswith("BTC 買い"))]
    a = {c: s.copy() for c, s in fr.items()}
    a["XLM"][a["XLM"].index >= f_] = -1.0                          # 建てる時刻以降だけを大きく変える
    ok.append(ck("先読みなし: 建てる時刻以降の FR は順位に影響しない", run(op, a, 30, f_, f_)[0].shorts.iloc[0] == wk.shorts.iloc[0]))
    b = {c: s.copy() for c, s in fr.items()}
    b["XLM"][(b["XLM"].index < f_) & (b["XLM"].index >= f_ - 24 * DAY)] = -1.0
    ok.append(ck("直前の FR は順位に反映される", "XLM" in run(op, b, 30, f_, f_)[0].longs.iloc[0]))
    g = lambda t, bp, trim: dict(t=t, bp=bp, trim=trim)
    ok.append(ck("読み方の線", [reading({30: g(*x), 24: g(0, y, 0), 36: g(0, z, 0)})[1] for x, y, z in
              (((2.0, 1, .1), 1, 1), ((1.99, 1, .1), 1, 1), ((3, 1, .1), 0, 1), ((3, 1, 0), 1, 1))]
              == ["土台あり"] + ["土台が弱い"] * 3))
    sys.exit(0 if all(ok) else 1)


if __name__ == "__main__":
    if sys.argv[1:] == ["--selftest"]:
        selftest()
    elif sys.argv[1:] == ["--run"]:
        main()
    else:
        raise SystemExit(__doc__)
