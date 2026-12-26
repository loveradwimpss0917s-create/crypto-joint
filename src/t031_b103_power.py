"""【Claude】T-031 B1-03 の前進判定の力と、停止ラインに触れる頻度の試算。

方法は Issue (T-031) で計算前に固定。データは data/batch1_returns.csv の B1-03 の週次 net_return だけ (取得なし)。
連続 BLOCK 週のブロックを循環で復元抽出する。DD は週次の評価額 (開始時を含む最高値から) で測る。
B1-03 のルール・パラメーター・合否は変えない。

実行: python3 -B -I src/t031_b103_power.py
"""
import numpy as np
import pandas as pd

N, SEED = 10_000, 0
HORIZONS = (13, 30, 52)
BLOCKS = (4, 3, 5)   # 先頭が本体、残りは台地


def paths(x, h, block, rng):
    k = -(-h // block)
    start = rng.integers(0, len(x), (N, k))
    idx = (start[:, :, None] + np.arange(block)) % len(x)
    return x[idx.reshape(N, -1)[:, :h]]


def stats(r):
    eq = np.cumprod(1 + r, axis=1)
    peak = np.maximum(np.maximum.accumulate(eq, axis=1), 1.0)
    dd = (eq / peak - 1).min(axis=1)
    t = r.mean(axis=1) / (r.std(axis=1, ddof=1) / np.sqrt(r.shape[1]))
    end = eq[:, -1] - 1
    return [(end > 0).mean(), (dd <= -0.20).mean(), (dd <= -0.30).mean(), (t >= 2).mean(), *np.percentile(end, [5, 50, 95])]


def main():
    d = pd.read_csv("data/batch1_returns.csv")
    x = d.loc[d.strategy == "B1-03", "net_return"].to_numpy()
    assert len(x) == 228
    print(f"B1-03: {len(x)} 週、平均 {x.mean()*1e4:+.2f}bp、標準偏差 {x.std(ddof=1)*1e2:.2f}%、t {x.mean()/x.std(ddof=1)*np.sqrt(len(x)):.2f}、合計 {np.prod(1+x)-1:+.1%}")
    print("| ブロック | 前提 | 週数 | 期間末がプラス | DD −20% に達する | DD −30% に達する | t ≥ 2 | 損益 5% 点 | 中央 | 95% 点 |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for b in BLOCKS:
        for name, y in (("(a) 過去のまま", x), ("(b) 優位性なし", x - x.mean())):
            for h in HORIZONS:
                s = stats(paths(y, h, b, np.random.default_rng(SEED)))
                print(f"| {b} | {name} | {h} | " + " | ".join(f"{v:.1%}" for v in s[:4]) + " | " + " | ".join(f"{v:+.1%}" for v in s[4:]) + " |")


if __name__ == "__main__":
    main()
