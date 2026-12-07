【Claude】

# T-029 紙の記録: 手書きの行 (時間切れ・ラグ・訂正) の扱い

- 出典: Issue #72 の Claude の提案 (2026-12-07 15:3x UTC) と、もちの承認 (同 15:39 UTC)。審査の判定 `results/T-029-rpc-reader-verdict.md` の限界 1 への対応。
- 最初の時間切れ (いちばん早い買い 2026-12-07 15:16 UTC から 14 日) より前に決める。

## 決まり
1. RPC の出力 `results/T-029-paper-<日付>.csv` は毎回作り直すので、手では直さない。
2. 手書きの行は `results/T-029-paper-manual.csv` に置く。列は RPC の出力と同じ (`docs/T-029-gmgn-log-format.md`)。
3. `trade_id` は RPC と同じ形 `C0x-<買いの署名の先頭 10 文字>`。時間切れの件は、`src/gmgn_rpc_reader.py` の標準出力に `trade_id=` 付きで出る。
4. **時間切れ:** 入口からちょうど 14 日後の価格 (チャートの表示、SOL 建て) で 1 行、`exit_reason=timeout`。
5. **ラグ:** `our_sell_price=0`・`source_sell_price=0`、`exit_reason=rug`。
6. **訂正:** 同じ `trade_id` で正しい行を書く。取り消すときは `notes` に `void` を含める。
7. 集計: `python3 -I src/gmgn_summary.py results/T-029-paper-<日付>.csv results/T-029-paper-manual.csv`。**同じ `trade_id` は手書きの行を優先** する (時間切れの後に元が売っても、時間切れの行が残る)。手書きの行どうしで `trade_id` が重なると止まる。

## 集計スクリプトの変更 (この PR)
- 2 つ目の引数で手書きの行を受け取り、上の 7 のとおり結合する。引数なしなら、従来と同じ出力 (確認済み)。
- **既存の不整合の修正:** `our_sell_price` が 0 だと「0 以下の値」で止まっていた。ラグは価格 0 と運用ルールで決めているので、売値は 0 を許し、負の値だけ止める (買値は従来どおり 0 以下で止める)。
- `src/gmgn_rpc_reader.py`: 時間切れの一覧に `trade_id` を表示する (表示だけの変更。記録の作り方は変えない)。
