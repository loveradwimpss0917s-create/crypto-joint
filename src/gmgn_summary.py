"""【Claude】T-029 GMGN の記録の集計。

運用ルール: prereg/T-029-gmgn-operating-rules_2026-12-07.md
様式: docs/T-029-gmgn-log-format.md
データの取得はしない (もちが入力した CSV を読むだけ)。

実行: python3 -I src/gmgn_summary.py <記録の CSV> [手書きの行の CSV]
手書きの行 (時間切れ・ラグ・訂正。results/T-029-paper-manual.csv) を渡すと、RPC の記録と結合する。
同じ trade_id は手書きの行を優先する (Issue #72、もち承認 2026-12-07 15:39 UTC)。
"""
import sys

import numpy as np
import pandas as pd

PAPER_COST_DEFAULT = 0.05   # 実弾 10 件未満のときの紙の往復コスト (仮定)
LIVE_N_FOR_COST = 10
LOT_FRACTION = 0.05         # MaxDD (参考) の 1 件のロット = 元手の 5%
BOOT_N, BOOT_SEED = 10_000, 0
STAGE1 = {"n": 7, "ev": 0.03, "win": 0.60, "streak": 3}
STAGE2_N = 30
# 保有時間の基準 (prereg/T-029-hold-time-criterion_2026-12-07.md、判定 results/T-029-manual-hold-verdict.md)
HOLD_K = 7                  # 最初の 7 件 (close_time、our_buy_time、trade_id の順)
HOLD_N_MIN = 5.0            # 中央値がこれ未満 (分) なら「コピーできない型」→ 試行開始・引き上げの対象外
HOLD_PLATEAU = (4.0, 5.0, 6.0)
# 比例売りの出口 (prereg/T-029-proportional-exit_2026-12-08.md): 判定に使うのは、登録のマージ以降に最初の買いがあった行だけ
PROP_STYLES = ("prop", "prop_r0.8", "prop_r1.2")
PROP_START = pd.Timestamp("2026-12-08 10:07:04", tz="UTC")   # PR #82 (事前登録) のマージ時刻

REQUIRED = ["trade_id", "mode", "source", "exit_style", "token", "our_buy_time", "our_buy_price",
            "close_time", "our_sell_price"]


def check_columns(df, name):
    """見出しに必須の列がそろっているか (手書きの列名の打ち間違いで、止まらずに集計が壊れるのを防ぐ)。"""
    miss = [c for c in REQUIRED if c not in df.columns]
    if miss:
        raise SystemExit(f"{name}: 必須の列がない: {miss} (列名の打ち間違いを確認)")


def merge_manual(d, m):
    """手書きの行 m で、同じ trade_id の行を置き換え、ない trade_id は足す。"""
    if m.trade_id.duplicated().any():
        raise SystemExit(f"手書きの行で trade_id の重複: {sorted(m.trade_id[m.trade_id.duplicated()])}")
    replaced = sorted(set(d.trade_id) & set(m.trade_id))
    print(f"手書きの行: {len(m)} 件 (うち RPC の行を置き換え {len(replaced)} 件)")
    return pd.concat([d[~d.trade_id.isin(m.trade_id)], m], ignore_index=True)


def load(path, manual=None):
    d = pd.read_csv(path, dtype={"notes": str})
    check_columns(d, path)
    if manual:
        m = pd.read_csv(manual, dtype={"notes": str})
        check_columns(m, manual)
        d = merge_manual(d, m)
    if d.trade_id.duplicated().any():
        raise SystemExit(f"trade_id の重複: {sorted(d.trade_id[d.trade_id.duplicated()])}")
    bad = sorted(set(d["mode"]) - {"live", "paper"})
    if bad:
        raise SystemExit(f"mode の値が不正: {bad}")
    d["notes"] = d.get("notes", pd.Series("", index=d.index)).fillna("")
    d = d[~d.notes.str.contains("void", case=False)].copy()
    blank = d[REQUIRED].isna().any(axis=1)
    if blank.any():
        cols = sorted({c for c in REQUIRED if d.loc[blank, c].isna().any()})
        raise SystemExit(f"必須の項目が空の行: {list(d.trade_id[blank])} (空の列: {cols})")
    for c in ("our_buy_time", "close_time"):
        d[c] = pd.to_datetime(d[c], utc=True)
    if (d.close_time < d.our_buy_time).any():
        raise SystemExit(f"手仕舞いが入口より前: {list(d.trade_id[d.close_time < d.our_buy_time])}")
    if (pd.to_numeric(d.our_buy_price) <= 0).any():
        raise SystemExit("our_buy_price に 0 以下の値")
    if (pd.to_numeric(d.our_sell_price) < 0).any():   # 0 はラグ (運用ルールで価格 0 と決めている) なので許す
        raise SystemExit("our_sell_price に負の値")
    live = d["mode"] == "live"
    for c in ("buy_sol", "sell_sol"):
        if c not in d.columns or d.loc[live, c].isna().any():
            raise SystemExit(f"実弾の行に {c} がない")
    return d.sort_values("close_time").reset_index(drop=True)


def paper_cost(d):
    """紙の往復コスト。開始手順 改訂 1 (docs/T-029-paper-start-rev1.md §4) により、
    実弾のコピーを「元の売買価格」と比べて測る (遅れ・スリッページ・手数料をすべて含む)。
    元の買値・売値の両方がある実弾の行 (コピーの実弾) が 10 件未満なら仮定の 5%。"""
    live = d[d["mode"] == "live"]
    for c in ("source_buy_price", "source_sell_price"):
        if c not in live.columns:
            live = live.iloc[0:0]
    if len(live):
        live = live[pd.to_numeric(live.source_buy_price, errors="coerce").gt(0)
                    & pd.to_numeric(live.source_sell_price, errors="coerce").gt(0)]
    if len(live) < LIVE_N_FOR_COST:
        return PAPER_COST_DEFAULT, (f"仮定 {PAPER_COST_DEFAULT:.1%} (元の売買価格のある実弾のコピー "
                                    f"{len(live)} 件 < {LIVE_N_FOR_COST})")
    ratio = (live.sell_sol / live.buy_sol) / (live.source_sell_price.astype(float) / live.source_buy_price.astype(float))
    c = float(np.median(1 - ratio))
    return c, f"実弾のコピー {len(live)} 件を元の売買価格と比べた中央値 {c:.2%}"


def net(d, cost):
    gross = d.our_sell_price / d.our_buy_price
    paper = gross * (1 - cost) - 1
    live = d.sell_sol / d.buy_sol - 1 if "sell_sol" in d.columns else paper
    return np.where(d["mode"] == "live", live, paper)


def max_streak(x):
    best = cur = 0
    for v in x:
        cur = cur + 1 if v <= 0 else 0
        best = max(best, cur)
    return best


def mdd_fixed_fraction(x):
    eq = np.cumprod(np.r_[1.0, 1 + LOT_FRACTION * np.asarray(x)])
    return float((eq / np.maximum.accumulate(eq) - 1).min())


def boot_ci(x):
    x = np.asarray(x)
    if len(x) < 2:
        return float("nan"), float("nan")
    rng = np.random.default_rng(BOOT_SEED)
    m = rng.choice(x, size=(BOOT_N, len(x)), replace=True).mean(axis=1)
    return float(np.quantile(m, 0.025)), float(np.quantile(m, 0.975))


def stats(x):
    x = np.asarray(x, dtype=float)
    lo, hi = boot_ci(x)
    s = {"n": len(x), "ev": x.mean(), "med": np.median(x), "win": (x > 0).mean(), "streak": max_streak(x),
         "best": x.max(), "worst": x.min(), "ev_ex_best": (x.sum() - x.max()) / (len(x) - 1) if len(x) > 1 else float("nan"),
         "lo": lo, "hi": hi, "mdd": mdd_fixed_fraction(x)}
    s["stage1"] = (s["n"] >= STAGE1["n"] and s["ev"] >= STAGE1["ev"] and s["win"] >= STAGE1["win"]
                   and s["streak"] <= STAGE1["streak"])
    s["stage2"] = s["n"] >= STAGE2_N and s["lo"] > 0
    return s


def hold_gate(d):
    """紙・exit_style=source の候補ごとに、最初の HOLD_K 件の保有時間 (分) の中央値と、基準の可否を返す。"""
    p = d[(d["mode"] == "paper") & (d.exit_style == "source")].copy()
    p["hold_min"] = (p.close_time - p.our_buy_time).dt.total_seconds() / 60
    out = {}
    for src, g in p.groupby("source"):
        g = g.sort_values(["close_time", "our_buy_time", "trade_id"]).head(HOLD_K)
        med = float(g.hold_min.median())
        done = len(g) >= HOLD_K
        out[src] = {"n": len(g), "med": med, "done": done,
                    "under": {n: med < n for n in HOLD_PLATEAU},
                    "excluded": done and med < HOLD_N_MIN}
    return out


def pct(v):
    return "—" if pd.isna(v) else f"{v * 100:+.1f}%"


def mark(v):
    return "対象外" if v is None else ("○" if v else "×")


def main():
    d = load(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    old = d.exit_style.isin(PROP_STYLES) & (d.our_buy_time < PROP_START)
    if old.any():
        print(f"比例売りの出口の行のうち、数え直しの開始 ({PROP_START}) より前の買い {int(old.sum())} 件は判定に使わない (参考)")
        d = d[~old].reset_index(drop=True)
    cost, note = paper_cost(d)
    d["net"] = net(d, cost)
    print(f"記録: {len(d)} 件 (void を除く)、期間 {d.close_time.min()} 〜 {d.close_time.max()}")
    print(f"紙の往復コスト: {note}\n")
    gate = hold_gate(d)
    print("| コピー元 | mode | 出口 | 件数 | EV | 95% 区間 | 中央値 | 勝率 | 最大連敗 | 最良 | 最悪 | 最良を除く EV | MaxDD (5%/件) | 試行開始 | 引き上げ |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for (src, mode, ex), g in d.groupby(["source", "mode", "exit_style"]):
        s = stats(g.net)
        if mode == "paper" and (ex == "source" or ex in PROP_STYLES) and gate.get(src, {}).get("excluded"):
            s["stage1"] = s["stage2"] = None   # 保有時間の基準で対象外 (prop も同じ。Game の実弾と出口 D には当てはめない)
        print(f"| {src} | {mode} | {ex} | {s['n']} | {pct(s['ev'])} | {pct(s['lo'])} 〜 {pct(s['hi'])} | {pct(s['med'])} | "
              f"{s['win'] * 100:.0f}% | {s['streak']} | {pct(s['best'])} | {pct(s['worst'])} | {pct(s['ev_ex_best'])} | "
              f"{s['mdd'] * 100:.1f}% | {mark(s['stage1'])} | {mark(s['stage2'])} |")
    print(f"\n## 保有時間の基準 (紙・出口 source、最初の {HOLD_K} 件の保有の中央値。{HOLD_N_MIN:g} 分未満は試行開始・引き上げの対象外)")
    print("| コピー元 | 件数 (最大 7) | 中央値 (分) | " + " | ".join(f"{n:g} 分未満" for n in HOLD_PLATEAU) + " | 判定 |")
    print("|---|---|---|" + "---|" * len(HOLD_PLATEAU) + "---|")
    for src, h in gate.items():
        verdict = ("対象外 (コピーできない型)" if h["excluded"] else "基準を満たす") if h["done"] else f"未定 ({HOLD_K} 件未満)"
        print(f"| {src} | {h['n']} | {h['med']:.2f} | " + " | ".join("該当" if h["under"][n] else "—" for n in HOLD_PLATEAU)
              + f" | {verdict} |")
    p = d[d["mode"] == "paper"]
    pair = p.pivot_table(index=["source", "token", "our_buy_time"], columns="exit_style", values="net", aggfunc="first")
    if {"source", "D"} <= set(pair.columns):
        pair = pair.dropna(subset=["source", "D"])
        if len(pair):
            diff = pair["D"] - pair["source"]
            lo, hi = boot_ci(diff)
            print(f"\n## 出口の比較 (紙、同じ入口の組 {len(pair)} 件): D − 元の出口 = 平均 {pct(diff.mean())} "
                  f"(95% 区間 {pct(lo)} 〜 {pct(hi)})、D の方が良い組 {(diff > 0).mean() * 100:.0f}%")
    live = d[d["mode"] == "live"]
    if len(live):
        fee_cols = [c for c in ("fee_platform_sol", "fee_priority_sol", "fee_jito_sol") if c in live.columns]
        if fee_cols:
            fees = live[fee_cols].sum(min_count=1)
            print("\n## 実弾の手数料の合計 (SOL): " + "、".join(f"{c} {v:.4f}" for c, v in fees.items() if pd.notna(v)))


if __name__ == "__main__":
    main()
