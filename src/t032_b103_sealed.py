"""【Claude】T-032: B1-03 の封印期間 (2024-07〜2026-10) での生存確認。1 回だけ実行する。

方法と判定の線は prereg/ の T-032 の登録ファイルで固定。計算は src/t012_b103_plateau.py (T-012 で監査済み) の
run / summary をそのまま使い、変えるのは期間だけ。

引数なし            : 封印期間は取得しない。探索期間の 228 週の再現と、判定の線の見分ける力だけを出す
--open-seal         : 封印期間を取得して 1 回だけ判定する (kinoko と もち の承認後のみ)。結果 CSV が既にあれば実行しない

実行: python3 -B -I src/t032_b103_sealed.py [--open-seal]
"""
import argparse
import importlib.util
import os
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("t012", os.path.join(HERE, "t012_b103_plateau.py"))
t012 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(t012)

LS = (30, 24, 36)                 # 先頭が本体、残りは台地
T_PASS = 1.645                    # 片側 5%
FIRST = pd.Timestamp("2024-07-02", tz="UTC")
LAST = pd.Timestamp("2026-10-20", tz="UTC")   # 翌週火曜 2026-10-27 の始値まで。2026-11 以降は使わない
OUT = os.path.join(HERE, "..", "results", "T-032-B103-sealed-weeks.csv")


def verdict(m30, t30, m24, m36):
    if m30 <= 0:
        return "なし"
    return "あり" if t30 >= T_PASS and m24 > 0 and m36 > 0 else "不明"


def tstat(x):
    return x.mean() / x.std(ddof=1) * np.sqrt(len(x))


def power(res, n=121, trials=10_000, block=4):
    """探索期間の週次ネットを連続 4 週のブロックで復元抽出し、判定がどう出るかを数える。"""
    j = pd.DataFrame({L: res[L].net for L in LS}).dropna().to_numpy()
    for name, shift in (("過去と同じ強さ", 0.0), ("過去の半分の強さ", 0.5), ("優位性なし", 1.0)):
        x = j - shift * j.mean(axis=0)
        rng = np.random.default_rng(0)
        idx = (rng.integers(0, len(x), (trials, -(-n // block)))[:, :, None] + np.arange(block)) % len(x)
        r = x[idx.reshape(trials, -1)[:, :n]]
        m, sd = r.mean(axis=1), r[:, :, 0].std(axis=1, ddof=1)
        v = [verdict(a[0], a[0] / s * np.sqrt(n), a[1], a[2]) for a, s in zip(m, sd)]
        print(f"| {name} | " + " | ".join(f"{v.count(k) / trials:.1%}" for k in ("あり", "不明", "なし")) + " |")


def load(first, last, cut=None):
    """first〜last (YYYY-MM) の月次ファイルだけを並列で取得する。404 の月は銘柄・種類ごとにすべて表示する。

    探索期間の確認と封印期間の判定で同じ関数を使う。範囲外の行が 1 つでもあればエラー終了する。
    cut を渡すと、受信直後に cut (最後の手仕舞いの時刻) より後の行を捨てる。cut の日の日足は始値だけを残す。
    FR の決済時刻には数ミリ秒の遅れが付くことがあるので、時刻は 1 時間単位に切り捨てて比べる。
    """
    months = [(p.year, p.month) for p in pd.period_range(first, last, freq="M")]
    lo = pd.Timestamp(first + "-01", tz="UTC")
    hi = pd.Timestamp(last + "-01", tz="UTC") + pd.offsets.MonthBegin(1)

    def one(job):
        tmpl, sym, y, m = job
        try:
            raw = t012.fetch(tmpl.format(s=sym, y=y, m=m))
        except t012.urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        with t012.zipfile.ZipFile(t012.io.BytesIO(raw)) as z:
            text = z.read(z.namelist()[0]).decode()
        rows = [r for r in t012.csv.reader(t012.io.StringIO(text)) if r and r[0].isdigit()]
        if cut is not None:
            cut_ms = int(cut.timestamp() * 1000)
            rows = [r for r in rows if int(r[0]) // 3_600_000 * 3_600_000 <= cut_ms]
            if tmpl == t012.KL_URL:
                rows = [[r[0], r[1], "nan", "nan", "nan"] if int(r[0]) == cut_ms else r for r in rows]
        return rows

    jobs = [(u, c + "USDT", y, m) for u in (t012.KL_URL, t012.FR_URL) for c in t012.COINS for y, m in months]
    with ThreadPoolExecutor(16) as ex:
        got = dict(zip(jobs, ex.map(one, jobs)))
    kl, fr = {}, {}
    for c in t012.COINS:
        s = c + "USDT"
        for u, name in ((t012.KL_URL, "日足"), (t012.FR_URL, "FR")):
            miss = [f"{y}-{m:02d}" for y, m in months if got[(u, s, y, m)] is None]
            if miss:
                print(f"- ファイルなし {c} {name} ({len(miss)} か月): " + ", ".join(miss))
        k = [r for y, m in months for r in got[(t012.KL_URL, s, y, m)] or []]
        f = [r for y, m in months for r in got[(t012.FR_URL, s, y, m)] or []]
        kl[c] = pd.DataFrame({"open": [float(r[1]) for r in k], "close": [float(r[4]) for r in k]},
                             index=pd.to_datetime([int(r[0]) for r in k], unit="ms", utc=True)).sort_index()
        fr[c] = pd.Series([float(r[-1]) for r in f],
                          index=pd.to_datetime([int(r[0]) for r in f], unit="ms", utc=True)).sort_index()
        for v in (kl[c], fr[c]):
            assert v.index.is_unique
            assert len(v) == 0 or (v.index.min() >= lo and v.index.max() < hi)
            assert cut is None or len(v) == 0 or v.index.max().floor("h") <= cut, "測定範囲より後の行が残っている"
    return kl, fr


def check_complete(kl, fr, first, end):
    """成績を計算する前のデータの確認。

    - 日足の途中の欠けは、日付をすべて表示する。計算では元のルールどおり、必要な価格がない週だけその銘柄を外す
    - FR の欠けは 0 とみなさず、エラー終了する。最初の日足から最後の日足までの日 d ごとに、(d 00:00, d+1 日 00:00] の FR が 3 件以上あり、d+1 日 00:00 の決済を含む
      (週の FR の数え方と同じ区切り。最後の週の end 00:00 の決済も対象になる)
    - 除くのは、end より前に日足が終わった銘柄 (上場廃止) の、実際の最後の日足の日だけ
    """
    for c in kl:
        days = kl[c].index
        if len(days) == 0:
            continue
        gap = pd.date_range(days[0], days[-1], freq="D").difference(days)
        if len(gap):
            print(f"- 日足の途中の欠け {c} ({len(gap)} 日): " + ", ".join(str(g.date()) for g in gap))
        need = pd.date_range(days[0], days[-1], freq="D")
        need = need[(need >= first) & (need < end)]
        if days[-1] < end:
            print(f"- 途中で終わる銘柄 {c}: 最後の日足 {days[-1].date()}")
            need = need[need != days[-1]]
        at = fr[c].index.floor("h")
        for d in need:
            x = d + t012.DAY
            n = int(((at > d) & (at <= x)).sum())
            if n < 3 or x not in at:
                raise RuntimeError(f"{c}: {d.date()} の FR が足りない ({n} 件、翌 00:00 の決済 {'あり' if x in at else 'なし'})")


def table(res):
    print("| L | 区分 | 週数 | 平均ネット (bp/週) | t | 勝率 | Sharpe | 合計 (複利) | MaxDD | 最悪週 | 価格 / FR / コスト (bp/週) | 5 分割 (bp/週) |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for L in LS:
        s = t012.summary(res[L])
        print(f"| {L} | {'本体' if L == 30 else '台地'} | {s['n']} | {s['mean_bp']:+.2f} | {s['t']:.2f} | {s['win']:.1f}% | "
              f"{s['sharpe']:.2f} | {s['total']:+.1f}% | {s['mdd']:.1f}% | {s['worst']:+.2f}% ({s['worst_at']}) | "
              f"{s['price_bp']:+.1f} / {s['fund_bp']:+.1f} / {-s['cost_bp']:.1f} | "
              + " / ".join(f"{v:+.1f}" for v in s["splits"]) + " |")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--open-seal", action="store_true")
    a = ap.parse_args()
    if not a.open_seal:
        kl, fr = load("2019-12", "2024-06")   # 封印期間の月は含まない
        res = {L: t012.run(kl, fr, L) for L in LS}
        chk = t012.check_base(res[30])
        print("探索期間の再現:", chk)
        assert chk["n_mine"] == chk["n_ref"] == chk["n_both"] == 228 and chk["net"] < 1e-12
        table(res)
        print("\n| 本当の強さ | 「あり」と出る | 「不明」と出る | 「なし」と出る |\n|---|---|---|---|")
        power(res)
        return
    if os.path.exists(OUT):
        raise SystemExit("封印期間の結果が既にあるため、実行しない (1 回だけ)")
    end = LAST + 7 * t012.DAY
    kl, fr = load("2024-05", "2026-10", cut=end)   # 2024-05・06 はルックバック用
    check_complete(kl, fr, FIRST, end)
    t012.FIRST, t012.LAST = FIRST, LAST
    res = {L: t012.run(kl, fr, L) for L in LS}
    if any(len(r) != 121 or not np.isfinite(r.to_numpy()).all() for r in res.values()):
        raise RuntimeError(f"121 週そろわない、または値が欠けている: { {L: len(r) for L, r in res.items()} }")
    pd.concat({f"L{L}": r for L, r in res.items()}, axis=1).to_csv(OUT)
    table(res)
    m = {L: res[L].net.mean() for L in LS}
    print("\n判定 (優位性):", verdict(m[30], tstat(res[30].net), m[24], m[36]))


if __name__ == "__main__":
    main()
