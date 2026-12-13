"""【Claude】T-029 候補の選び直し 2 回目: 公開 Solana RPC で過去 28 日 (4 週) を読み、週ごとの保有・件数・売らずに持つ割合でふるう。

事前登録: prereg/T-029-candidate-screen2_2026-12-10.md

- 読み取り専用。秘密鍵・署名・送信は一切しない。RPC の呼び出しは src/gmgn_rpc_reader.py の rpc()
  (getSignaturesForAddress と getTransaction 以外は拒否) だけを使う。
- 署名の取得・USDC 建ての判定は src/gmgn_screen.py (1 回目) の signatures_window・is_usdc_trade と同じ。
- 売買の判定・取引の組み立ては gmgn_rpc_reader の classify・build と同じ (最初の買いで建て、最初の売りで手仕舞い)。
  窓より前に買った分は数えない。
- 損益は計算も表示もしない (過去の成績で選ばないため)。

実行: python3 -B -I src/gmgn_screen2.py <一覧の CSV (id,address)> <キャッシュ用ディレクトリ> <出力の CSV>
"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gmgn_rpc_reader as g  # noqa: E402
import gmgn_screen as sc  # noqa: E402

WEEKS = 4
WEEK = pd.Timedelta(days=7)
MAX_TX = 4000                      # 1 ウォレットあたり新しい方から読む取引の上限
O_AGE = pd.Timedelta(days=7)       # 建ててからこの長さ売りがなければ「売らずに持つ」
H_MIN, K_MIN, O_MAX, S_MIN = 60.0, 20, 0.20, 0.80
PLATEAU = {"H": (48.0, 60.0, 72.0), "K": (16, 20, 24), "O": (0.16, 0.20, 0.24), "S": (0.64, 0.80, 0.96)}


def measure(addr, cid, cache, now):
    start = now - WEEKS * WEEK
    sigs, hit = sc.signatures_window(addr, start, MAX_TX)
    ev, n_trade, n_usdc = [], 0, 0
    for s in sigs:
        tx = g.get_tx(s, cache)
        if tx is None or tx.get("blockTime") is None:
            continue
        t = pd.Timestamp(tx["blockTime"], unit="s", tz="UTC")
        if t < start:
            continue
        kind, mint, sol, q = g.classify(tx, addr)
        if kind != "other":
            n_trade += 1
            ev.append((t, kind, mint, sol, q, s))
        elif sc.is_usdc_trade(tx, addr):
            n_usdc += 1
    ev.sort(key=lambda e: e[0])
    rows, open_pos = g.build(ev, cid)
    # 週ごとの保有の中央値 (その週に手仕舞いした取引。week1 が直近の 7 日)
    week_med, week_n = [], []
    for k in range(WEEKS):
        hi, lo = now - k * WEEK, now - (k + 1) * WEEK
        h = pd.Series([(r["close_time"] - r["our_buy_time"]).total_seconds() / 60 for r in rows
                       if lo <= r["close_time"] < hi], dtype=float)
        week_n.append(len(h))
        week_med.append(h.median() if len(h) else float("nan"))
    # 上限に当たった = 窓の始まりまでたどれなかった (4 週を読めていない)。この場合は H を満たさないとみなす (事前登録 §2)
    full = not hit
    # 売らずに持つ割合: 建ててから O_AGE 以上たった取引のうち、売りが 1 回もない (保有中) もの
    old_closed = sum(1 for r in rows if now - r["our_buy_time"] >= O_AGE)
    old_open = sum(1 for bt, _, _ in open_pos.values() if now - bt >= O_AGE)
    den = old_closed + old_open
    return {"id": cid, "address": addr, "tx_read": len(sigs), "cap_hit": hit, "four_weeks_read": full,
            "trades_sol": n_trade, "trades_usdc": n_usdc,
            "sol_share": n_trade / (n_trade + n_usdc) if n_trade + n_usdc else float("nan"),
            "closed": len(rows), "open_now": len(open_pos),
            **{f"w{k + 1}_n": week_n[k] for k in range(WEEKS)},
            **{f"w{k + 1}_hold_med_min": week_med[k] for k in range(WEEKS)},
            "hold_min_week_med": min(week_med) if all(n > 0 for n in week_n) else float("nan"),
            "old_open": old_open, "old_total": den, "unsold_share": old_open / den if den else float("nan")}


def passes(r, h, k, o, s):
    """4 条件すべて。値が測れない (nan) ものは満たさないとみなす。"""
    return bool(r["four_weeks_read"] and r["hold_min_week_med"] >= h and r["closed"] >= k
                and r["unsold_share"] <= o and r["sol_share"] >= s)


def fmt(v, spec):
    return "—" if pd.isna(v) else format(v, spec)


def main():
    lst, cache, out_csv = sys.argv[1], sys.argv[2], sys.argv[3]
    os.makedirs(cache, exist_ok=True)
    led = pd.read_csv(lst, dtype=str)
    if list(led.columns[:2]) != ["id", "address"] or led.id.duplicated().any() or led.address.duplicated().any():
        raise SystemExit("一覧の CSV は列 id,address で、id・address の重複なし")
    now = pd.Timestamp.now(tz="UTC")
    print(f"窓: {now - WEEKS * WEEK} 〜 {now} ({WEEKS} 週)、1 ウォレット最大 {MAX_TX} 取引")
    res = [measure(r.address, r.id, cache, now) for r in led.itertuples()]
    d = pd.DataFrame(res)
    d["pass_main"] = [passes(r, H_MIN, K_MIN, O_MAX, S_MIN) for r in res]
    base = {"H": H_MIN, "K": K_MIN, "O": O_MAX, "S": S_MIN}
    for key, vals in PLATEAU.items():
        for v in vals:
            p = dict(base, **{key: v})
            d[f"pass_{key}{v:g}"] = [passes(r, p["H"], p["K"], p["O"], p["S"]) for r in res]
    print("| id | 読んだ取引 | 上限 | 4 週を読めた | 売買 (SOL) | USDC 建て | SOL の割合 | 手仕舞い済み | 週ごとの件数 (直近→) | "
          "週ごとの保有の中央値 (分、直近→) | 7 日以上売らない / 7 日以上前に建てた | 売らずに持つ割合 | 通過 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in d.itertuples():
        wn = "・".join(str(getattr(r, f"w{k + 1}_n")) for k in range(WEEKS))
        wm = "・".join(fmt(getattr(r, f"w{k + 1}_hold_med_min"), ".1f") for k in range(WEEKS))
        print(f"| {r.id} | {r.tx_read} | {'○' if r.cap_hit else ''} | {'○' if r.four_weeks_read else '×'} | {r.trades_sol} | "
              f"{r.trades_usdc} | {fmt(r.sol_share, '.0%')} | {r.closed} | {wn} | {wm} | {r.old_open} / {r.old_total} | "
              f"{fmt(r.unsold_share, '.0%')} | {'○' if r.pass_main else '×'} |")
    chosen = list(d.id[d["pass_main"]][:10])
    print(f"\n通過 {int(d['pass_main'].sum())} 人。新しい候補プール (一覧の順で先頭 10 人まで): {chosen}")
    print("\n## 台地 (通過の人数。S は 1 回目の値の固定の前提で、参考)")
    for key, vals in PLATEAU.items():
        print(f"- {key}: " + "、".join(f"{v:g} → {int(d[f'pass_{key}{v:g}'].sum())} 人 {list(d.id[d[f'pass_{key}{v:g}']])}"
                                       for v in vals))
    d.to_csv(out_csv, index=False)
    print(f"\n結果 → {out_csv}")


if __name__ == "__main__":
    main()
