"""Z1 (T-011): 各チェーンの TVL 系列の「最初の日付」だけを確認する。

README 運用ルール 9 / T-010 判定 条件 2 の破棄の設計:
  - api.llama.fi は期間を指定できず全期間を返す。
  - 受信した JSON を解析した直後に、2024-06-30 より後の行を破棄する。
    破棄の前に、値・件数を使う処理 (ログ・表示・診断) を一切挟まない。
  - 破棄を適用できない (形式が想定外) 場合はエラー終了する。
    エラーメッセージにも値・件数を含めない。
  - 出力するのは、チェーン名・最初の日付・取得日 (as-of, UTC) だけ。TVL の値は出力しない。

実行: python3 -I src/z1_tvl_firstdate.py
"""
import datetime as dt
import json
import time
import urllib.error
import urllib.request

CHAINS = {  # 銘柄: DefiLlama のチェーン名
    "ETH": "Ethereum", "BNB": "BSC", "SOL": "Solana", "AVAX": "Avalanche",
    "TRX": "Tron", "NEAR": "Near", "ADA": "Cardano",
}
SEAL_CUTOFF = int(dt.datetime(2024, 7, 1, tzinfo=dt.timezone.utc).timestamp())  # この時刻以上は破棄


class SealError(Exception):
    pass


def fetch_raw(name):
    url = f"https://api.llama.fi/v2/historicalChainTvl/{name}"
    for i in range(5):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError:
            raise
        except Exception:
            if i == 4:
                raise
            time.sleep(2 ** i)


def discard_sealed(raw):
    """受信直後の破棄。2024-06-30 以前の日付 (int, UTC 秒) のリストだけを返す。

    値 (tvl) は取り出さない。形式が想定外なら、値や件数を含まないメッセージで SealError。
    """
    try:
        data = json.loads(raw)
    except Exception:
        raise SealError("JSON として解析できない") from None
    del raw
    if not isinstance(data, list):
        raise SealError("応答がリストでない")
    kept = []
    for row in data:
        if not isinstance(row, dict) or "date" not in row:
            raise SealError("日付の欄がない行がある")
        d = row["date"]
        if isinstance(d, str) and d.isdigit():
            d = int(d)
        if not isinstance(d, int) or isinstance(d, bool):
            raise SealError("日付の形式が想定外")
        if d < SEAL_CUTOFF:
            kept.append(d)
    del data
    return kept


def main():
    asof = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    print(f"as-of (取得日時): {asof}")
    for sym, name in CHAINS.items():
        kept = discard_sealed(fetch_raw(name))
        if not kept:
            print(f"{sym}\t{name}\t探索期間内のデータなし")
            continue
        first = dt.datetime.fromtimestamp(min(kept), dt.timezone.utc).date()
        print(f"{sym}\t{name}\t最初の日付 {first}")


if __name__ == "__main__":
    main()
