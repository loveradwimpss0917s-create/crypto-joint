"""【Claude】T-029 参考値: 候補プール (S02・S05・S15) の過去の損益 (比例売りの出口)。**参考・判定に不使用。**

依頼: Issue #72 のもちのコメント (kinoko の指示 2026-12-10)。過去 7 日と 30 日、比例売りの出口・往復コスト 5% 仮定で、
件数・EV・勝率・中央値を出す。候補の選別・判定には使わない (判定は入れ替え後の前向きの紙の記録のまま。勝者の呪いを避けるため)。

- 読み取り専用。RPC は gmgn_rpc_reader.rpc() (getSignaturesForAddress と getTransaction 以外は拒否) だけ。
- 売買の判定・比例売りの組み立ては gmgn_rpc_reader の classify・mint_balances・build_prop と同じ。署名の取得は gmgn_screen の
  signatures_window と同じ (窓の始まり以降を新しい方から、上限 MAX_TX まで)。
- 損益は gmgn_summary の net (紙: 売値/買値 × (1 − 5%) − 1) と stats と同じ計算。
- 窓に入れるのは、窓の中で建てて (最初の買い) 窓の中で全量を手仕舞いした取引だけ。保有中の取引は件数だけ出す。

実行: python3 -B -I src/gmgn_past_reference.py <キャッシュ用ディレクトリ> <出力の CSV>
"""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gmgn_rpc_reader as g  # noqa: E402
import gmgn_screen as sc  # noqa: E402
import gmgn_summary as su  # noqa: E402

WINDOWS = (7, 30)
MAX_TX = 5000
COST = su.PAPER_COST_DEFAULT


def main():
    cache, out_csv = sys.argv[1], sys.argv[2]
    os.makedirs(cache, exist_ok=True)
    led = pd.read_csv(g.LEDGER, dtype=str)
    now = pd.Timestamp.now(tz="UTC")
    start = now - pd.Timedelta(days=max(WINDOWS))
    print(f"【参考・判定に不使用】実行時刻 {now}、読む期間 {start} 〜 (最長 {max(WINDOWS)} 日、1 人最大 {MAX_TX} 取引)、往復コスト {COST:.0%}")
    rows, opens, info = [], [], []
    for r in led.itertuples():
        sigs, hit = sc.signatures_window(r.full_address, start, MAX_TX)
        bev = []
        for s in sigs:
            tx = g.get_tx(s, cache)
            if tx is None or tx.get("blockTime") is None:
                continue
            t = pd.Timestamp(tx["blockTime"], unit="s", tz="UTC")
            if t < start:
                continue
            kind, mint, sol, q = g.classify(tx, r.full_address)
            if mint is not None:
                bev.append((t, kind, mint, sol, q, s) + g.mint_balances(tx, r.full_address, mint))
        bev.sort(key=lambda e: e[0])
        for style, r_cut in g.PROP_R.items():
            prow, popen = g.build_prop(bev, r.id, style, r_cut)
            rows += prow
            opens += [{"source": r.id, "exit_style": style, "our_buy_time": p["t"]} for p in popen.values()]
        info.append(f"- {r.id}: 読んだ取引 {len(sigs)}{' (上限に当たった)' if hit else ''}")
    print("\n".join(info))
    d = pd.DataFrame(rows)
    d["net"] = su.net(d, COST)
    d.to_csv(out_csv, index=False)
    op = pd.DataFrame(opens, columns=["source", "exit_style", "our_buy_time"])
    print("\n| 候補 | 窓 | 出口 | 件数 | EV | 95% 区間 | 中央値 | 勝率 | 最大連敗 | 最良 | 最悪 | 最良を除く EV | MaxDD (5%/件) | 最悪日 (5%/件) | 保有中 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for cid in led.id:
        for w in WINDOWS:
            ws = now - pd.Timedelta(days=w)
            for style in g.PROP_R:
                x = d[(d.source == cid) & (d.exit_style == style) & (d.our_buy_time >= ws)].sort_values(["close_time", "trade_id"])
                n_open = int(((op.source == cid) & (op.exit_style == style) & (op.our_buy_time >= ws)).sum())
                if x.empty:
                    print(f"| {cid} | {w} 日 | {style} | 0 | — | — | — | — | — | — | — | — | — | — | {n_open} |")
                    continue
                s = su.stats(x.net)
                day = (x.net * su.LOT_FRACTION).groupby(x.close_time.dt.date).sum().min()
                ci = "—" if np.isnan(s["lo"]) else f"{s['lo']:+.1%} 〜 {s['hi']:+.1%}"
                exb = "—" if np.isnan(s["ev_ex_best"]) else f"{s['ev_ex_best']:+.1%}"
                print(f"| {cid} | {w} 日 | {style} | {s['n']} | {s['ev']:+.1%} | {ci} | {s['med']:+.1%} | {s['win']:.0%} | "
                      f"{s['streak']} | {s['best']:+.1%} | {s['worst']:+.1%} | {exb} | {su.mdd_fixed_fraction(x.net):.1%} | {day:+.1%} | {n_open} |")
    print(f"\n【参考・判定に不使用】行 → {out_csv}")


if __name__ == "__main__":
    main()
