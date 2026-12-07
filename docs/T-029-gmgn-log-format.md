【Claude】

# T-029 GMGN の記録の様式

運用ルール: `prereg/T-029-gmgn-operating-rules_2026-12-07.md`
集計: `python3 -I src/gmgn_summary.py <記録の CSV>` (CSV は UTF-8、1 行 = 決済済みの 1 件。未決済の件は入れない)

## 列

| 列 | 必須 | 内容 |
|---|---|---|
| trade_id | ○ | 一意の番号 (例 G-0001) |
| mode | ○ | `live` (実弾) / `paper` (紙) |
| source | ○ | コピー元のラベル (`Game`、候補は `C01`〜`C10` など)。ルール D 単体の売買は `rule_D` |
| exit_style | ○ | `source` (元と同じ時に売る) / `D` (D のトレーリング出口) |
| token | ○ | トークンのミントアドレス |
| source_buy_time | | 元の買いの時刻 (UTC、`2026-12-08 03:15:20`) |
| source_buy_price | | 元の買いの価格 (USD) |
| our_buy_time | ○ | こちらの入口の時刻 (実弾 = 約定、紙 = 見つけた時点) |
| our_buy_price | ○ | こちらの入口の価格 (USD、GMGN の画面の値) |
| close_time | ○ | 手仕舞いの時刻 |
| our_sell_price | ○ | 手仕舞いの価格 (USD、画面の値。分けて売った場合は数量で加重した平均) |
| buy_sol | 実弾 ○ | 支払った SOL の合計 (手数料込み) |
| sell_sol | 実弾 ○ | 受け取った SOL の合計 (手数料差し引き後) |
| fee_platform_sol | | プラットフォーム手数料 (SOL) |
| fee_priority_sol | | 優先手数料 (SOL) |
| fee_jito_sol | | Jito のチップ (SOL) |
| exit_reason | | `source_sold` / `trailing` / `stop` / `manual` など |
| sol_usd | | 手仕舞い時の SOL の価格 (USD) |
| notes | | 自由記述 |

## 決まり
- 紙の記録は、実際には買わない。入口は見つけた時点の価格で、後から有利な価格に直さない。
- Game の売買は、紙で `exit_style=source` と `exit_style=D` の 2 行を記録する (同じ trade の比較用に、`token` と `our_buy_time` をそろえる)。実弾の行はこれとは別に記録する。
- 記録した行は消さない・直さない。誤りは `notes` に訂正の旨を書いた新しい行で直し、元の行の `notes` に `void` と書く (集計では `void` の行を除く)。

## 集計の出力 (コピー元 × mode × exit_style ごと)
- 件数、EV (1 件あたりのネットの平均)、中央値、勝率、最大連敗、最良・最悪の 1 件、最良の 1 件を除いた EV (大当たり 1 件への依存)
- EV の 95% 信頼区間 (ブートストラップ 10,000 回、種 0)
- 1 件を元手の 5% とした場合の評価額の MaxDD (参考)
- バーの判定: 試行開始 (7 件・EV +3%・勝率 60%・連敗 3) と、ロット引き上げ (30 件・信頼区間の下限 > 0)
- 紙の往復コスト: 実弾 10 件未満は 5%、10 件以上は実弾から測った中央値
- 出口の比較: 同じ入口の `source` と `D` の組のネットの差の平均
