【Claude】

# T-007 V1 件数カウント結果: **未達 (60 件 < 654 件) → V1 は見送り**

- スクリプト: `src/v1_event_count.py`
  - 承認: b7ece0f (2026-12-05T03:54 もち)
  - 再承認: 5ddfb7b (2026-12-05T05:14 もち。通信エラー時の再試行の追加のみ)
- 設定: k = 2.0、L = 30 日、H = 5 日 (ドラフト §3〜4 の基準設定 1 つだけ)
- 読んだデータ: 日足の列 0 (開始時刻) と列 7 (売買代金) だけ。2020-01〜2024-06 の月次ファイルのみで、封印ガードは作動していない
- 判定基準 (`results/T-007-verdict.md` §2): 合算の取引件数 ≥ 654 件で固定、届かなければ見送り (前提を変えての再計算はしない)

## 結論
- **合算の取引件数は 60 件で、必要件数 654 件の約 9% にとどまった。V1 は見送りとする。**
- イベントの総数も 116 件 (全銘柄日の約 0.4%) しかない。ドラフト §7 で見込んだ「k = 2 を超える日が全体の 1〜3%」を大きく下回った。
- ETH・XRP・FIL はイベントが 0 件だった。
- 合格条件の n ≥ 30 は満たすが、想定効果 +1.0%、σ 9% の前提では検出力が大きく足りない。
- 前提 (k、σ、想定効果) を変えて計算し直すことはしない (判定の指示どおり)。

## 実行の経過
1. 1 回目 (b7ece0f): LINKUSDT の後で `http.client.RemoteDisconnected` が起き、異常終了した。出力は下の (a)。
2. 2 回目 (b7ece0f、変更なし): ADAUSDT の後で同じエラーが起き、異常終了した。出力は (a) の先頭 4 行と同じ。
3. 再試行を追加し (5ddfb7b)、もちの再承認を得てから 3 回目を実行した。正常に終了した。出力は下の (b) で、全文をそのまま載せる。
   - (b) の最初の 7 銘柄の件数は、(a) と完全に一致した。

### (a) 1 回目の途中出力 (異常終了)
```
ETHUSDT: events 0, trades 0, ignored while holding 0 | 
BNBUSDT: events 14, trades 5, ignored while holding 9 | 2020: ev 11 / tr 4, 2022: ev 3 / tr 1
XRPUSDT: events 0, trades 0, ignored while holding 0 | 
ADAUSDT: events 9, trades 2, ignored while holding 7 | 2020: ev 9 / tr 2
DOGEUSDT: events 10, trades 6, ignored while holding 4 | 2020: ev 7 / tr 4, 2021: ev 2 / tr 1, 2022: ev 1 / tr 1
SOLUSDT: events 5, trades 2, ignored while holding 3 | 2020: ev 2 / tr 1, 2022: ev 2 / tr 1, 2023: ev 1 / tr 0
LINKUSDT: events 2, trades 2, ignored while holding 0 | 2022: ev 2 / tr 2
```

### (b) 3 回目の出力 (正常終了、全文そのまま)
```
ETHUSDT: events 0, trades 0, ignored while holding 0 | 
BNBUSDT: events 14, trades 5, ignored while holding 9 | 2020: ev 11 / tr 4, 2022: ev 3 / tr 1
XRPUSDT: events 0, trades 0, ignored while holding 0 | 
ADAUSDT: events 9, trades 2, ignored while holding 7 | 2020: ev 9 / tr 2
DOGEUSDT: events 10, trades 6, ignored while holding 4 | 2020: ev 7 / tr 4, 2021: ev 2 / tr 1, 2022: ev 1 / tr 1
SOLUSDT: events 5, trades 2, ignored while holding 3 | 2020: ev 2 / tr 1, 2022: ev 2 / tr 1, 2023: ev 1 / tr 0
LINKUSDT: events 2, trades 2, ignored while holding 0 | 2022: ev 2 / tr 2
AVAXUSDT: events 4, trades 3, ignored while holding 1 | 2020: ev 2 / tr 1, 2021: ev 2 / tr 2
DOTUSDT: events 1, trades 1, ignored while holding 0 | 2022: ev 1 / tr 1
LTCUSDT: events 1, trades 1, ignored while holding 0 | 2020: ev 1 / tr 1
BCHUSDT: events 7, trades 6, ignored while holding 1 | 2022: ev 7 / tr 6
ETCUSDT: events 8, trades 4, ignored while holding 4 | 2021: ev 6 / tr 2, 2022: ev 2 / tr 2
TRXUSDT: events 26, trades 14, ignored while holding 12 | 2020: ev 1 / tr 1, 2021: ev 12 / tr 5, 2022: ev 7 / tr 2, 2023: ev 5 / tr 5, 2024: ev 1 / tr 1
XLMUSDT: events 13, trades 6, ignored while holding 7 | 2020: ev 8 / tr 3, 2023: ev 3 / tr 2, 2024: ev 2 / tr 1
EOSUSDT: events 10, trades 4, ignored while holding 6 | 2020: ev 2 / tr 2, 2022: ev 8 / tr 2
ATOMUSDT: events 1, trades 1, ignored while holding 0 | 2023: ev 1 / tr 1
NEARUSDT: events 3, trades 1, ignored while holding 2 | 2021: ev 3 / tr 1
UNIUSDT: events 2, trades 2, ignored while holding 0 | 2021: ev 1 / tr 1, 2022: ev 1 / tr 1
FILUSDT: events 0, trades 0, ignored while holding 0 | 
MONTHLY trades (all coins):
  2020-02: events 1, trades 1
  2020-03: events 7, trades 2
  2020-04: events 9, trades 4
  2020-05: events 4, trades 1
  2020-07: events 9, trades 3
  2020-09: events 1, trades 1
  2020-10: events 11, trades 6
  2020-11: events 1, trades 1
  2021-02: events 4, trades 2
  2021-03: events 3, trades 1
  2021-05: events 1, trades 1
  2021-06: events 4, trades 3
  2021-11: events 1, trades 1
  2021-12: events 13, trades 4
  2022-04: events 4, trades 3
  2022-05: events 7, trades 2
  2022-06: events 4, trades 4
  2022-07: events 1, trades 1
  2022-08: events 9, trades 3
  2022-10: events 1, trades 1
  2022-12: events 8, trades 5
  2023-01: events 2, trades 1
  2023-03: events 2, trades 2
  2023-05: events 1, trades 1
  2023-06: events 2, trades 2
  2023-07: events 3, trades 2
  2024-03: events 1, trades 1
  2024-04: events 2, trades 1
POOLED trades: 60  needed 654 -> NOT MET
```

## 見込みが外れた理由についての所見 (判定には使わない)
- ドラフト §7 の「1〜3%」は、データを見ずに置いた仮定だった。
- 実際には、先物と現物の売買代金の比率は銘柄ごとに安定していた。直前 30 日の中央値の 2 倍まで跳ねる日はまれだった。
- イベントは 2020 年 (先物上場の初期) と、2021-12・2022 年に偏っていた。手数料ゼロ期間 (2022-07〜2023-03) への目立つ集中はなかった。
  - この期間の取引件数は 13 件 (2022-07 に 1、2022-08 に 3、2022-10 に 1、2022-12 に 5、2023-01 に 1、2023-03 に 2)。
- k を下げれば件数は増える。しかし、それは件数を見た後に前提を変えることになる。新規仮説として出し直す場合でも、この結果を見た上での提案であることを明記する必要がある。
