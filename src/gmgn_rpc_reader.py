"""【Claude】T-029 候補ウォレットの売買を公開 Solana RPC から読み取り、紙のコピーの記録 (exit_style=source) を作る。

根拠: Issue #72 (kinoko の判断 2026-12-08: 公開 Solana RPC からの自動読み取りを採用)、
      docs/T-029-paper-start-rev1.md (履歴から全件、入口・出口は候補の実際の売買価格)。

- 読み取り専用。秘密鍵・署名・送信は一切しない。使う RPC メソッドは getSignaturesForAddress と getTransaction だけ。
- 接続先: https://api.mainnet-beta.solana.com (キーなし・公開)。
- 数え始め: START 以降のブロック時刻の取引だけ。候補プールの入れ替え (prereg/T-029-candidate-screen_2026-12-08.md §4) で、
  START = PR #89 のマージ時刻 2026-12-09 12:21:49 UTC、候補は data/gmgn_candidates_2026-12-09.csv (S02・S05・S15)。
  入れ替え前 (C01〜C10、START = PR #77 のマージ時刻 2026-12-07 15:11:59 UTC) の記録は参考として results/ に残す。
- 取得した取引の JSON はキャッシュ (引数のディレクトリ) に保存し、2 回目以降は取り直さない。記録は毎回キャッシュから作り直す (決定的)。

売買の判定 (1 取引ごと、候補ウォレットの残高の変化から):
- SOL の変化 = ウォレットの lamports の変化 + ウォレットが持つ WSOL の変化 (手数料込み)。
- SOL・WSOL 以外のミントで、ウォレットの残高が変わったものがちょうど 1 つの取引だけを売買として扱う。
  - そのミントが増え、SOL が減った → 買い。価格 = 減った SOL ÷ 増えたトークンの量 (SOL 建て、手数料込み)
  - そのミントが減り、SOL が増えた → 売り。価格 = 増えた SOL ÷ 減ったトークンの量
  - それ以外 (送金、USDC 建ての売買、複数ミント、失敗した取引) は売買として扱わず、件数だけ数える。
- 取引の組み立て (開始手順 改訂 1 §1・§2): ミントごとに、最初の買いで建て、保有中の買い増しは数えず、最初の売り (量にかかわらず) で手仕舞い。
  手仕舞いの後の買いは新しい取引。
- 価格は SOL 建て (損益は価格の比なので、USD でなくてよい)。notes に price_unit=SOL と書く。

出力:
- <出力の CSV>: 手仕舞い済みの紙の記録 (docs/T-029-gmgn-log-format.md の列、mode=paper・exit_style=source)
- 標準出力: 候補ごとの件数、保有中の件数、14 日を超えた保有中の件 (時間切れの価格は手で記録が必要)、売買と扱わなかった取引の件数

実行: python3 -I src/gmgn_rpc_reader.py <キャッシュ用ディレクトリ> <出力の CSV>
"""
import http.client
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request

import pandas as pd

RPC = "https://api.mainnet-beta.solana.com"
START = pd.Timestamp("2026-12-09 12:21:49", tz="UTC")   # PR #89 (ふるいの結果) のマージ時刻 = 候補プールの入れ替え。以前は 2026-12-07 15:11:59
LEDGER = "data/gmgn_candidates_2026-12-09.csv"          # 新しい候補プール S02・S05・S15。以前は data/gmgn_candidates_2026-12-07.csv
WSOL = "So11111111111111111111111111111111111111112"
TIMEOUT_DAYS = 14
SLEEP = 0.5           # 公開 RPC への負荷を抑える (1 秒に 2 件まで。0.25 秒では 429 で停止したため、2026-12-08)
MAX_RETRY = 8
RETRY_CODES = {429, 500, 502, 503, 504}   # 混雑・一時的な障害は待って再試行する
BACKOFF_MAX = 120     # 1 回の待ちの上限 (秒)
RETRY_RPC_ERRORS = {-32019}   # JSON-RPC エラーで再試行するのは -32019 (Failed to query long-term storage) だけ。待ちと上限は HTTP と同じ。使い切ったら全体を止める (Issue #72 もちの条件付き承認 2026-12-19)
ALLOWED_METHODS = {"getSignaturesForAddress", "getTransaction"}
TX_VERSION = 1      # 取引の形式 version 1 まで受け付ける (初回実行で version 1 の取引により停止したため。PR #78 の後の修正)
PROP_R = {"prop": 0.01, "prop_r0.8": 0.008, "prop_r1.2": 0.012}   # 比例売りの出口の打ち切り R と台地 (prereg/T-029-proportional-exit_2026-12-08.md)
MIN_BUY_SOL = 0.01  # 支払いがこれ未満の「買い」は売買以外 (エアドロップ・送金の受け取りを除く。もちの判定 results/T-029-rpc-reader-verdict.md)。売りには下限なし


def backoff(err, i):
    """待つ秒数。相手が Retry-After (秒) を返せばそれに従い、なければ 2, 4, 8, ... 秒。どちらも BACKOFF_MAX まで。"""
    ra = err.headers.get("Retry-After") if err is not None and err.headers is not None else None
    try:
        wait = float(ra)
    except (TypeError, ValueError):
        wait = 2 ** (i + 1)
    if not math.isfinite(wait):   # nan・inf は指数の待ちに落とす
        wait = 2 ** (i + 1)
    return min(max(wait, 1.0), BACKOFF_MAX)


def rpc(method, params):
    if method not in ALLOWED_METHODS:  # 読み取り専用の保証
        raise ValueError(f"許可していないメソッド: {method}")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for i in range(MAX_RETRY):
        req = urllib.request.Request(RPC, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                out = json.loads(r.read())
            time.sleep(SLEEP)
            if "error" in out:
                err = out["error"]
                code = err.get("code") if isinstance(err, dict) else None
                if code in RETRY_RPC_ERRORS and i < MAX_RETRY - 1:
                    print(f"RPC_RETRY {code} {method} {i + 1}", file=sys.stderr, flush=True)   # 再試行回数を実行ログに残す
                    time.sleep(backoff(None, i))
                    continue
                raise RuntimeError(err)
            return out["result"]
        except urllib.error.HTTPError as e:   # URLError の子なので先に捕まえる
            if e.code in RETRY_CODES and i < MAX_RETRY - 1:
                time.sleep(backoff(e, i))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException):
            # 接続失敗・タイムアウト・読み取り中の切断。読み取り専用で冪等なので同じ上限で再試行する
            if i < MAX_RETRY - 1:
                time.sleep(backoff(None, i))
                continue
            raise
    raise RuntimeError("再試行の上限")


def signatures_since(addr):
    """START 以降の署名を、新しい順に全部たどってから古い順に返す (失敗した取引は除く)。"""
    out, before = [], None
    while True:
        params = {"limit": 1000}
        if before:
            params["before"] = before
        page = rpc("getSignaturesForAddress", [addr, params])
        if not page:
            break
        stop = False
        for s in page:
            bt = s.get("blockTime")
            if bt is None:
                continue
            if pd.Timestamp(bt, unit="s", tz="UTC") < START:
                stop = True
                break
            if s.get("err") is None:
                out.append(s["signature"])
        if stop or len(page) < 1000:
            break
        before = page[-1]["signature"]
    return out[::-1]


def get_tx(sig, cache):
    path = os.path.join(cache, sig + ".json")
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    tx = rpc("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": TX_VERSION,
                                      "commitment": "finalized"}])
    if tx is not None:
        with open(path, "w") as f:
            json.dump(tx, f)
    return tx


def classify(tx, wallet):
    """(kind, mint, sol_change, token_change) を返す。kind は buy / sell / other。"""
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return "other", None, 0.0, 0.0
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in tx["transaction"]["message"]["accountKeys"]]
    if wallet not in keys:
        return "other", None, 0.0, 0.0
    i = keys.index(wallet)
    sol = (meta["postBalances"][i] - meta["preBalances"][i]) / 1e9
    chg = {}
    for side, sign in (("preTokenBalances", -1), ("postTokenBalances", 1)):
        for b in meta.get(side) or []:
            if b.get("owner") != wallet:
                continue
            amt = float(b["uiTokenAmount"].get("uiAmountString") or 0)
            chg[b["mint"]] = chg.get(b["mint"], 0.0) + sign * amt
    sol += chg.pop(WSOL, 0.0)
    moved = {m: v for m, v in chg.items() if abs(v) > 0}
    if len(moved) != 1:
        return "other", None, sol, 0.0
    mint, q = next(iter(moved.items()))
    if q > 0 and sol < 0:
        if -sol < MIN_BUY_SOL:
            return "other", mint, sol, q
        return "buy", mint, sol, q
    if q < 0 and sol > 0:
        return "sell", mint, sol, q
    return "other", mint, sol, q


def mint_balances(tx, wallet, mint):
    """取引の前後の、候補が持ち主のそのミントの残高 (pre, post)。"""
    meta = tx.get("meta") or {}
    out = []
    for side in ("preTokenBalances", "postTokenBalances"):
        out.append(sum(float(b["uiTokenAmount"].get("uiAmountString") or 0) for b in meta.get(side) or []
                       if b.get("owner") == wallet and b.get("mint") == mint))
    return tuple(out)


def build_prop(events, cid, style, r_cut):
    """比例売りの出口 (exit_style=prop*)。events: 時刻順の (time, kind, mint, sol, qty, sig, pre_bal, post_bal)。
    kind が other の行は、そのミントの残高の動き (送金) として最大値の更新だけに使う。"""
    open_pos, rows = {}, []
    for t, kind, mint, sol, q, sig, pre, post in events:
        p = open_pos.get(mint)
        if kind == "buy" and p is None:
            open_pos[mint] = {"t": t, "price": -sol / q, "sig": sig, "rem": 1.0, "sold": [], "peak": post}
            continue
        if p is None:
            continue
        p["peak"] = max(p["peak"], pre, post)
        if kind != "sell":
            continue   # 買い増し・送金は紙では何もしない (残高の最大値だけ更新)
        f = min(1.0, -q / pre) if pre > 0 else 1.0
        price = sol / -q
        w = p["rem"] * f
        if post <= r_cut * p["peak"]:
            w = p["rem"]   # 残りが僅少 → 紙の残りも全部この売りで売ったとみなす
        p["sold"].append((w, price, sig))
        p["rem"] -= w
        if p["rem"] <= 1e-12:
            open_pos.pop(mint)
            sp = sum(wi * pi for wi, pi, _ in p["sold"])
            rows.append({"trade_id": f"{cid}-{p['sig'][:10]}-{style}", "mode": "paper", "source": cid,
                         "exit_style": style, "token": mint, "source_buy_time": p["t"], "source_buy_price": p["price"],
                         "our_buy_time": p["t"], "our_buy_price": p["price"], "close_time": t,
                         "source_sell_price": sp, "our_sell_price": sp, "exit_reason": "source_sold",
                         "notes": f"price_unit=SOL; R={r_cut:g}; sells={len(p['sold'])}; rpc buy={p['sig']} last_sell={sig}"})
    return rows, open_pos


def build(events, cid):
    """events: 時刻順の (time, kind, mint, sol, qty, sig)。手仕舞い済みの行と保有中の一覧を返す。"""
    open_pos, rows, n = {}, [], 0
    for t, kind, mint, sol, q, sig in events:
        if kind == "buy" and mint not in open_pos:
            open_pos[mint] = (t, -sol / q, sig)
        elif kind == "sell" and mint in open_pos:
            bt, bp, bsig = open_pos.pop(mint)
            sp = sol / -q
            n += 1
            rows.append({"trade_id": f"{cid}-{bsig[:10]}", "mode": "paper", "source": cid, "exit_style": "source",
                         "token": mint, "source_buy_time": bt, "source_buy_price": bp, "our_buy_time": bt,
                         "our_buy_price": bp, "close_time": t, "source_sell_price": sp, "our_sell_price": sp,
                         "exit_reason": "source_sold", "notes": f"price_unit=SOL; rpc buy={bsig} sell={sig}"})
        # 保有中の買い増し・保有していないミントの売り (START より前に買った分) は数えない
    return rows, open_pos


def main():
    cache, out_csv = sys.argv[1], sys.argv[2]
    os.makedirs(cache, exist_ok=True)
    led = pd.read_csv(LEDGER, dtype=str)
    now = pd.Timestamp.now(tz="UTC")
    all_rows = []
    print(f"数え始め: {START}  実行時刻: {now}")
    print("| 候補 | 署名 | 買い | 売り | 売買以外 | 手仕舞い済み | 保有中 | 14 日超の保有中 | prop 手仕舞い済み | prop 保有中 |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for _, r in led.iterrows():
        sigs = signatures_since(r.full_address)
        ev, bev, cnt = [], [], {"buy": 0, "sell": 0, "other": 0}
        for s in sigs:
            tx = get_tx(s, cache)
            if tx is None or tx.get("blockTime") is None:
                cnt["other"] += 1
                continue
            t = pd.Timestamp(tx["blockTime"], unit="s", tz="UTC")
            if t < START:
                continue
            kind, mint, sol, q = classify(tx, r.full_address)
            cnt[kind] += 1
            if kind != "other":
                ev.append((t, kind, mint, sol, q, s))
            if mint is not None:
                bev.append((t, kind, mint, sol, q, s) + mint_balances(tx, r.full_address, mint))
        ev.sort(key=lambda e: e[0])
        bev.sort(key=lambda e: e[0])
        rows, open_pos = build(ev, r.id)
        prop_late = []
        for style, r_cut in PROP_R.items():
            prow, popen = build_prop(bev, r.id, style, r_cut)
            all_rows += prow
            if style == "prop":
                n_prop, n_prop_open = len(prow), len(popen)
                for m, p in popen.items():
                    if now - p["t"] > pd.Timedelta(days=TIMEOUT_DAYS):
                        done = 1 - p["rem"]
                        avg = sum(wi * pi for wi, pi, _ in p["sold"]) / done if done > 0 else float("nan")
                        prop_late.append(f"    時間切れ (prop): trade_id={r.id}-{p['sig'][:10]}-prop {m} (建て {p['t']}) "
                              f"売れた割合 {done:.1%}・その加重平均 {avg:.3e} SOL・残り {p['rem']:.1%}")
        late = [m for m, (bt, _, _) in open_pos.items() if now - bt > pd.Timedelta(days=TIMEOUT_DAYS)]
        print(f"| {r.id} | {len(sigs)} | {cnt['buy']} | {cnt['sell']} | {cnt['other']} | {len(rows)} | "
              f"{len(open_pos)} | {len(late)} | {n_prop} | {n_prop_open} |")
        for m in late:
            print(f"    時間切れの価格を手で記録: trade_id={r.id}-{open_pos[m][2][:10]} {m} (建て {open_pos[m][0]})")
        for line in prop_late:
            print(line)
        all_rows += rows
    cols = ["trade_id", "mode", "source", "exit_style", "token", "source_buy_time", "source_buy_price",
            "our_buy_time", "our_buy_price", "close_time", "source_sell_price", "our_sell_price",
            "exit_reason", "notes", "buy_sol", "sell_sol"]   # buy_sol・sell_sol は紙なので空 (集計スクリプトとの互換のため)
    pd.DataFrame(all_rows, columns=cols).to_csv(out_csv, index=False)
    print(f"\n手仕舞い済みの紙の記録 {len(all_rows)} 件 (source と prop の 3 通りの合計) → {out_csv}")


if __name__ == "__main__":
    main()
