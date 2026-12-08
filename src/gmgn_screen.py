"""【Claude】T-029 候補の選び直し: 公開 Solana RPC で過去 7 日の保有時間を測り、ふるいにかける。

事前登録: prereg/T-029-candidate-screen_2026-12-08.md

- 読み取り専用。秘密鍵・署名・送信は一切しない。RPC の呼び出しは src/gmgn_rpc_reader.py の rpc()
  (getSignaturesForAddress と getTransaction 以外は拒否) だけを使う。
- 売買の判定・取引の組み立ては gmgn_rpc_reader の classify・build・build_prop と同じ。
- 損益は計算も表示もしない (過去の成績で選ばないため)。

実行: python3 -B -I src/gmgn_screen.py <一覧の CSV (id,address)> <キャッシュ用ディレクトリ> <出力の CSV>
"""
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gmgn_rpc_reader as g  # noqa: E402

WINDOW_DAYS = 7
MAX_TX = 1500                      # 1 ウォレットあたり新しい方から読む取引の上限
H_MIN, K_MIN, S_MIN = 60.0, 7, 0.80
PLATEAU = {"H": (48.0, 60.0, 72.0), "K": (6, 7, 8), "S": (0.64, 0.80, 0.96)}
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def signatures_window(addr, start, cap):
    """start 以降の署名を新しい方から最大 cap 件たどり、古い順に返す (失敗した取引は除く)。上限に当たったかも返す。"""
    out, before, hit = [], None, False
    while True:
        params = {"limit": 1000}
        if before:
            params["before"] = before
        page = g.rpc("getSignaturesForAddress", [addr, params])
        if not page:
            break
        stop = False
        for s in page:
            bt = s.get("blockTime")
            if bt is None:
                continue
            if pd.Timestamp(bt, unit="s", tz="UTC") < start:
                stop = True
                break
            if s.get("err") is None:
                out.append(s["signature"])
                if len(out) >= cap:
                    hit = stop = True
                    break
        if stop or len(page) < 1000:
            break
        before = page[-1]["signature"]
    return out[::-1], hit


def is_usdc_trade(tx, wallet):
    """USDC と別のトークンの 2 ミントが、候補の残高で動いた取引 (USDC 建ての売買とみなす)。"""
    meta = tx.get("meta") or {}
    chg = {}
    for side, sign in (("preTokenBalances", -1), ("postTokenBalances", 1)):
        for b in meta.get(side) or []:
            if b.get("owner") == wallet:
                chg[b["mint"]] = chg.get(b["mint"], 0.0) + sign * float(b["uiTokenAmount"].get("uiAmountString") or 0)
    moved = {m for m, v in chg.items() if abs(v) > 0 and m != g.WSOL}
    return USDC in moved and len(moved) == 2


def measure(addr, cid, cache, start, now):
    sigs, hit = signatures_window(addr, start, MAX_TX)
    ev, bev, n_trade, n_usdc, first_t = [], [], 0, 0, None
    for s in sigs:
        tx = g.get_tx(s, cache)
        if tx is None or tx.get("blockTime") is None:
            continue
        t = pd.Timestamp(tx["blockTime"], unit="s", tz="UTC")
        if t < start:
            continue
        first_t = t if first_t is None else min(first_t, t)
        kind, mint, sol, q = g.classify(tx, addr)
        if kind != "other":
            n_trade += 1
            ev.append((t, kind, mint, sol, q, s))
        elif is_usdc_trade(tx, addr):
            n_usdc += 1
        if mint is not None:
            bev.append((t, kind, mint, sol, q, s) + g.mint_balances(tx, addr, mint))
    ev.sort(key=lambda e: e[0])
    bev.sort(key=lambda e: e[0])
    rows, _ = g.build(ev, cid)
    prow, _ = g.build_prop(bev, cid, "prop", 0.01)
    hold = pd.Series([(r["close_time"] - r["our_buy_time"]).total_seconds() / 60 for r in rows], dtype=float)
    full = pd.Series([(r["close_time"] - r["our_buy_time"]).total_seconds() / 60 for r in prow], dtype=float)
    span_days = ((now - (first_t if hit and first_t is not None else start)).total_seconds() / 86400)
    sol_share = n_trade / (n_trade + n_usdc) if n_trade + n_usdc else float("nan")
    return {"id": cid, "address": addr, "tx_read": len(sigs), "cap_hit": hit, "span_days": round(span_days, 2),
            "trades_sol": n_trade, "trades_usdc": n_usdc, "sol_share": sol_share,
            "closed": len(rows), "closed_per_day": len(rows) / span_days if span_days > 0 else float("nan"),
            "hold_med_min": hold.median() if len(hold) else float("nan"),
            "full_exit_med_min": full.median() if len(full) else float("nan")}


def fmt(v, spec):
    return "—" if pd.isna(v) else format(v, spec)


def passes(r, h, k, s):
    return bool(r["closed"] >= k and r["hold_med_min"] >= h and r["sol_share"] >= s)


def main():
    lst, cache, out_csv = sys.argv[1], sys.argv[2], sys.argv[3]
    os.makedirs(cache, exist_ok=True)
    led = pd.read_csv(lst, dtype=str)
    if list(led.columns[:2]) != ["id", "address"] or led.id.duplicated().any() or led.address.duplicated().any():
        raise SystemExit("一覧の CSV は列 id,address で、id・address の重複なし")
    now = pd.Timestamp.now(tz="UTC")
    start = now - pd.Timedelta(days=WINDOW_DAYS)
    print(f"窓: {start} 〜 {now} ({WINDOW_DAYS} 日)、1 ウォレット最大 {MAX_TX} 取引")
    res = [measure(r.address, r.id, cache, start, now) for r in led.itertuples()]
    d = pd.DataFrame(res)
    d["pass_main"] = [passes(r, H_MIN, K_MIN, S_MIN) for r in res]
    for key, vals in PLATEAU.items():
        for v in vals:
            h, k, s = (v if key == "H" else H_MIN), (v if key == "K" else K_MIN), (v if key == "S" else S_MIN)
            d[f"pass_{key}{v:g}"] = [passes(r, h, k, s) for r in res]
    print("| id | 読んだ取引 | 上限 | 期間 (日) | 売買 (SOL) | USDC 建て | SOL の割合 | 手仕舞い済み | 1 日あたり | 保有の中央値 (分) | 全量の手仕舞いまで (分) | 通過 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in d.itertuples():
        print(f"| {r.id} | {r.tx_read} | {'○' if r.cap_hit else ''} | {r.span_days} | {r.trades_sol} | {r.trades_usdc} | "
              f"{fmt(r.sol_share, '.0%')} | {r.closed} | {fmt(r.closed_per_day, '.1f')} | {fmt(r.hold_med_min, '.1f')} | "
              f"{fmt(r.full_exit_med_min, '.1f')} | {'○' if r.pass_main else '×'} |")
    chosen = list(d.id[d["pass_main"]][:10])
    print(f"\n通過 {int(d['pass_main'].sum())} 人。新しい候補プール (一覧の順で先頭 10 人まで): {chosen}")
    print("\n## 台地 (通過の人数)")
    for key, vals in PLATEAU.items():
        print(f"- {key}: " + "、".join(f"{v:g} → {int(d[f'pass_{key}{v:g}'].sum())} 人 {list(d.id[d[f'pass_{key}{v:g}']])}" for v in vals))
    d.to_csv(out_csv, index=False)
    print(f"\n結果 → {out_csv}")


if __name__ == "__main__":
    main()
