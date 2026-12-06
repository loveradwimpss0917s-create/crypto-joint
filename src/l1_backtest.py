"""【Claude】L1 検証: 前日高値・安値のスイープ後の反転 (レバレッジ 5 倍・リスク 1%・分離マージン、ロスカットを再現)。

固定した事前登録: prereg/L1-sweep-reversal_2026-12-06.md (T-023、sha256 08015676…2401)。
タスク: tasks/T-025.md。実装上の解釈: prereg/L1-implementation-notes_2026-12-06.md (データ取得前に記録)。
件数確認: results/T-024-result.md (src/l1_count.py。シグナルの判定はこのスクリプトと同じ関数を使う)。
パラメーターの変更・追加探索はしない。本体 (B=60, H=720, m=0.5) と台地 6 通りを 1 回の実行で計算する。

実装 (固定ファイルの節):
- §3 シグナル: src/l1_count.py と同じ判定 (その日に最初に前日の高値/安値を抜けた B 分足が、終値でレンジ内に戻ったら逆張り)。
- §3 建玉: シグナルの足の次の足の始値。銘柄ごとに同時 1 つまで (保有中のシグナルは無視して件数を記録)。
- §3 損切り: ショート = 足の高値 + m×w、ロング = 足の安値 − m×w。建ててからの 1 分足で最初に届いた分で約定。
  約定価格は損切りの価格とその分の始値のうち不利な方。同じ分でロスカットの価格にも届いたら、ロスカット。
- §3 時間の手仕舞い: 建ててから H 分後の 1 分足の始値 (その分が欠けていれば、次にある分の始値)。
- §4 資金: 確定した損益だけの評価額 E (複利)。名目 N = min(0.01E/d, 5E/3)。d ≥ 1/5 − MMR なら建てない。
  ロスカット価格 = 建値 × (1 ∓ 1/5 ± MMR)。ロスカットの損失 = 証拠金 (N/5) + N × 0.05%。
- §6 コスト: 片道 BTC・ETH 0.08%、SOL 0.10% を、建て・手仕舞い (時間・損切り) の約定ごとに名目へ。ロスカットの約定には taker・
  スリッページを加えない (清算手数料だけ)。FR: 先物の期間は (建てた時刻, 手仕舞った時刻] の決済の実額 × 名目。現物の期間は 0。
  ロスカットした建玉の FR は、証拠金の中で精算されたものとして別に計上しない (T-021 と同じ扱い)。
- §7 単位: 生存バーはトレードごとの名目に対する bp。月次・DD は日次の評価額 (日末の終値で建玉の含み損益を評価)。
  月次は「日次の評価額の暦の月末」(T-021 判定の標準)。月 10 万円に必要な原資 = 100,000 ÷ 月次中央値。
- §9 封印: 2024-06 までの月だけ取得。2024-07-01 以降の行でエラー終了。手仕舞いが 2024-07-01 以降になるシグナルは使わない。

実行: python3 -I src/l1_backtest.py <キャッシュ用ディレクトリ>
"""
import csv
import io
import math
import os
import sys
import urllib.error
import zipfile

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import l1_count as lc  # noqa: E402  (承認済みの件数確認と同じ取得・足の作り方・定数を使う)

COINS, MMR, LEV, SEAL, SPLIT = lc.COINS, lc.MMR, lc.LEV, lc.SEAL, lc.SPLIT
BASE, PLATEAU = lc.BASE, lc.PLATEAU
COST = {"BTCUSDT": 0.0008, "ETHUSDT": 0.0008, "SOLUSDT": 0.0010}
LIQ_FEE = 0.0005
RISK, CAP = 0.01, 5 / 3
E0 = 1.0
TARGET_JPY = 100_000
FR_URL = lc.HOST + "/data/futures/um/monthly/fundingRate/{s}/{s}-fundingRate-{y}-{m:02d}.zip"
DAY = pd.Timedelta("1D")


# ---------------------------------------------------------------- データ
def load_fr(cache, info):
    fr = {}
    for s in COINS:
        y, m = info[s]["first_fut"]
        rows = []
        while (y, m) <= lc.LAST_MONTH:
            p = os.path.join(cache, "l1", "fr", s, f"{y}-{m:02d}.npy")
            if os.path.exists(p):
                a = np.load(p)
            else:
                try:
                    raw = lc.get(FR_URL.format(s=s, y=y, m=m))
                except urllib.error.HTTPError as e:
                    if e.code != 404:
                        raise
                    a = np.zeros((0, 2))
                else:
                    with zipfile.ZipFile(io.BytesIO(raw)) as z:
                        text = z.read(z.namelist()[0]).decode()
                    r = [x for x in csv.reader(io.StringIO(text)) if x and x[0].isdigit()]
                    a = np.array([(int(x[0]), float(x[-1])) for x in r], dtype=float).reshape(-1, 2)
                    if len(a) and a[:, 0].max() >= lc.SEAL_MS:
                        raise RuntimeError(f"FR {s}: 2024-07-01 以降の行 — 封印ガード")
                os.makedirs(os.path.dirname(p), exist_ok=True)
                np.save(p, a)
            rows.append(a)
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        a = np.concatenate(rows)
        t = pd.to_datetime(a[:, 0].astype("int64"), unit="ms", utc=True).floor("min")
        fr[s] = pd.Series(a[:, 1], index=t).sort_index()
    return fr


# ---------------------------------------------------------------- シグナル (l1_count.count と同じ判定)
def signals(df, s, p):
    B, H, m = p["B"], p["H"], p["m"]
    daily = df.groupby(df.index.floor("D")).agg(h=("h", "max"), l=("l", "min"))
    prev = daily.reindex(daily.index - DAY)
    prev.index = daily.index
    b = lc.bars(df, B)
    b["PH"] = b.day.map(prev.h)
    b["PL"] = b.day.map(prev.l)
    b["next_open"] = b.o.shift(-1)
    b["next_start"] = b.start.shift(-1)
    b = b[b.PH.notna() & b.PL.notna()]
    out = []
    for side in ("short", "long"):
        cross = (b.h > b.PH) if side == "short" else (b.l < b.PL)
        first = b[cross].groupby("day").head(1)
        for _, r in first.iterrows():
            both = r.h > r.PH and r.l < r.PL
            inside = r.PL < r.c < r.PH
            kind = "both" if both else ("signal" if inside else "breakout")
            rec = dict(coin=s, side=side, day=r.day, kind=kind, entry_t=r.next_start)
            if kind == "signal":
                w = (r.h - r.PH) if side == "short" else (r.PL - r.l)
                stop = r.h + m * w if side == "short" else r.l - m * w
                d = abs(r.next_open - stop) / r.next_open
                rec.update(stop=stop, d=d, too_wide=bool(d >= 1 / LEV - MMR[s]),
                           sealed=bool(pd.isna(r.next_start) or r.next_start + pd.Timedelta(minutes=H) >= SEAL))
            out.append(rec)
    ev = pd.DataFrame(out, columns=["coin", "side", "day", "kind", "entry_t", "stop", "d", "too_wide", "sealed"])
    # T-024 の誤り (object 型の列に ~ を掛けて除外が効かなかった) を繰り返さないよう、真偽値の列は bool 型にそろえる
    for col in ("too_wide", "sealed"):
        ev[col] = ev[col].fillna(False).astype(bool)
    return ev


# ---------------------------------------------------------------- 1 トレードの結末 (名目に依存しない)
def outcome(arr, ts, s, side, t0, stop, H, venue, fr):
    """arr = (o, h, l, c) の配列、ts = 分の時刻 (int ns)。名目 1 あたりの損益と手仕舞いの種類・時刻。"""
    sg = -1 if side == "short" else 1
    i0 = np.searchsorted(ts, t0.as_unit("ns").value)  # 次の足の最初の 1 分足 (その始値 = 次の足の始値)
    if i0 >= len(ts):
        return None
    p0 = arr[i0, 0]
    liq = p0 * (1 - 1 / LEV + MMR[s]) if sg > 0 else p0 * (1 + 1 / LEV - MMR[s])
    t_end = (t0 + pd.Timedelta(minutes=H)).as_unit("ns").value
    i1 = np.searchsorted(ts, t_end)  # 時間の手仕舞いの分 (その分がなければ次にある分)
    if i1 >= len(ts):
        return None
    o, h, l = arr[i0:i1, 0], arr[i0:i1, 1], arr[i0:i1, 2]
    if sg < 0:
        hit_stop, hit_liq = h >= stop, h >= liq
    else:
        hit_stop, hit_liq = l <= stop, l <= liq
    j_stop = int(np.argmax(hit_stop)) if hit_stop.any() else None
    j_liq = int(np.argmax(hit_liq)) if hit_liq.any() else None
    c = COST[s]
    if j_liq is not None and (j_stop is None or j_liq <= j_stop):
        # ロスカット (同じ分で損切りにも届いた場合を含む): 証拠金の全額 + 清算手数料。建てたときのコストは別に掛かっている
        tx = pd.Timestamp(ts[i0 + j_liq], tz="UTC")
        gap = (o[j_liq] - stop) * sg * -1 / p0  # 損切りを飛び越えた幅 (始値基準、正なら飛び越え)
        return dict(kind="liq", exit_t=tx, price=-1 / LEV, fr=0.0, cost=c + LIQ_FEE, entry_px=p0, exit_px=liq, beyond=False,
                    gap=gap, liq_px=liq)
    if j_stop is not None:
        tx = pd.Timestamp(ts[i0 + j_stop], tz="UTC")
        px = max(stop, o[j_stop]) if sg < 0 else min(stop, o[j_stop])
        kind = "stop"
    else:
        tx = pd.Timestamp(ts[i1], tz="UTC")
        px = arr[i1, 0]
        kind = "time"
    price = sg * (px / p0 - 1)
    f = 0.0
    if venue == "fut":
        r = fr[s]
        f = float(-sg * r[(r.index > t0) & (r.index <= tx)].sum())
    beyond = bool((stop - p0) * sg > 0)  # 建てた始値の時点で、すでに損切りの価格を越えていた (その分の始値で約定)
    return dict(kind=kind, exit_t=tx, price=price, fr=f, cost=2 * c, entry_px=p0, exit_px=px, gap=np.nan, liq_px=liq,
                beyond=beyond)


def trades_for(data, info, fr, p):
    """各銘柄のシグナル → 実際に建てたトレード (銘柄ごとに同時 1 つまで)。名目に依存しない部分。"""
    sigs, trades = [], []
    for s in COINS:
        df = data[s]
        arr = df[["o", "h", "l", "c"]].to_numpy()
        ts = df.index.as_unit("ns").asi8  # 分の時刻を ns の整数に揃える (pandas 3 は ms・us の分解能もありうる)
        y, m = info[s]["first_fut"]
        fut_from = pd.Timestamp(year=y, month=m, day=1, tz="UTC")
        ev = signals(df, s, p)
        ev["skipped_busy"] = False
        ev["no_data"] = False
        busy_until = None
        cand = ev[(ev.kind == "signal")].sort_values("entry_t")
        for i, r in cand.iterrows():
            if r.too_wide or r.sealed:
                continue
            if busy_until is not None and r.entry_t < busy_until:
                ev.at[i, "skipped_busy"] = True
                continue
            venue = "fut" if r.entry_t >= fut_from else "spot"
            o = outcome(arr, ts, s, r.side, r.entry_t, r.stop, p["H"], venue, fr)
            if o is None:  # 建てる分・手仕舞う分の 1 分足がデータの末尾より後 (封印の見送りがあるので、通常は起きない)
                ev.at[i, "no_data"] = True
                continue
            o.update(coin=s, side=r.side, entry_t=r.entry_t, d=r.d, venue=venue, day=r.day)
            trades.append(o)
            busy_until = o["exit_t"]
        sigs.append(ev)
    cols = ["kind", "exit_t", "price", "fr", "cost", "entry_px", "exit_px", "gap", "liq_px", "beyond",
            "coin", "side", "entry_t", "d", "venue", "day"]
    t = pd.DataFrame(trades, columns=cols).sort_values("entry_t").reset_index(drop=True)
    t["net"] = t.price + t.fr - t.cost
    return pd.concat(sigs, ignore_index=True), t


# ---------------------------------------------------------------- 口座 (複利・名目の決定)
def account(t, data):
    """建てた時点の確定済みの評価額 E で名目を決め、評価額の推移を作る。"""
    ev = [(r.exit_t, 0, i) for i, r in t.iterrows()] + [(r.entry_t, 1, i) for i, r in t.iterrows()]
    ev.sort(key=lambda x: (x[0].value, x[1]))  # 同じ時刻なら手仕舞いを先に
    E, N, pnl, E_in = E0, {}, {}, {}
    ruined = None
    for when, typ, i in ev:
        if typ == 1:
            if E <= 0:
                ruined = ruined or when
                N[i] = 0.0
                continue
            N[i] = min(RISK * E / t.at[i, "d"], CAP * E)
            E_in[i] = E
        else:
            pnl[i] = N.get(i, 0.0) * t.at[i, "net"]
            E += pnl[i]
    t = t.copy()
    t["N"] = pd.Series(N)
    t["pnl"] = pd.Series(pnl)
    t["E_in"] = pd.Series(E_in)
    # 日次の評価額: 各日の終わり (翌日 0:00) に、確定済み + 建玉中の含み損益 (直前の 1 分足の終値で評価)
    days = pd.date_range(t.entry_t.min().floor("D") + DAY, SEAL, freq="D")
    close = {s: data[s].c for s in COINS}
    eq = []
    for T in days:
        done = t[t.exit_t <= T]
        val = E0 + done.pnl.sum()
        op = t[(t.entry_t < T) & (t.exit_t > T)]
        for _, r in op.iterrows():
            c = close[r.coin]
            px = c.iloc[c.index.searchsorted(T) - 1]
            sg = -1 if r.side == "short" else 1
            val += max(r.N * sg * (px / r.entry_px - 1), -r.N / LEV) - r.N * COST[r.coin]  # 建てたときのコストは差し引く (FR の未決済分は含めない)
        eq.append(val)
    return t, pd.Series(eq, index=days), ruined


# ---------------------------------------------------------------- 集計
def mdd(e):
    e = pd.concat([pd.Series([E0]), e.reset_index(drop=True)])
    return float((e / e.cummax() - 1).min())


def monthly(eq):
    e = eq.copy()
    e.index = e.index - DAY  # 索引 T は T の 0:00 時点 (= 前日の終わり) の値。前日の日付に付け替えてから暦の月末をとる
    m = e.resample("ME").last()
    m = pd.concat([pd.Series([E0], index=[m.index[0] - pd.offsets.MonthEnd(1)]), m])
    return m.pct_change().dropna()


def tstats(x):
    n = len(x)
    if n < 2:
        return dict(n=n)
    return dict(n=n, mean=x.mean() * 1e4, t=x.mean() / x.std(ddof=1) * math.sqrt(n), win=(x > 0).mean() * 100)


def summary(t, eq):
    x = t.net
    s = tstats(x)
    sp = np.array_split(x.values, 5)
    dr = eq.pct_change().dropna()
    mr = monthly(eq)
    med = float(mr.median())
    s.update(pmc=(t.price - t.cost).mean() * 1e4, price=t.price.mean() * 1e4, fr=t.fr.mean() * 1e4, cost=t.cost.mean() * 1e4,
             splits=[v.mean() * 1e4 for v in sp], splits_pos=int(sum(v.mean() > 0 for v in sp)),
             total=(eq.iloc[-1] / E0 - 1) * 100, mdd=mdd(eq) * 100, worst_day=dr.min() * 100, worst_day_at=dr.idxmin().date(),
             worst_trade=x.min() * 1e4, med=med * 100, mmean=mr.mean() * 100, mworst=mr.min() * 100, months=len(mr),
             capital=(TARGET_JPY / med / 1e4) if med > 0 else float("nan"))
    return s


def line(tag, p, s):
    return (f"| {tag} | {p['B']} | {p['H']} | {p['m']} | {s['n']} | {s['mean']:+.2f} | {s['t']:.2f} | {s['win']:.1f}% | {s['pmc']:+.2f} | "
            f"{s['splits_pos']}/5 (" + " / ".join(f"{v:+.1f}" for v in s["splits"]) + f") | {s['total']:+.1f}% | {s['mdd']:.1f}% | "
            f"{s['worst_day']:+.2f}% ({s['worst_day_at']}) | {s['med']:+.2f}% | "
            + (f"約 {s['capital']:,.0f} 万円" if s['capital'] == s['capital'] else "算出不能") + " |")


def weekly_from_daily(eq, tuesdays):
    out = {}
    for t in tuesdays:
        a, b = eq.index.searchsorted(t), eq.index.searchsorted(t + 7 * DAY)
        if a < len(eq) and b < len(eq) and eq.index[a] == t and eq.index[b] == t + 7 * DAY:
            out[t] = eq.iloc[b] / eq.iloc[a] - 1
    return pd.Series(out)


def main():
    cache = sys.argv[1]
    data, info = lc.load(cache)
    for p in [BASE] + PLATEAU:  # 損益の計算・FR の取得の前に、シグナルの判定が件数確認 (T-024、承認済み) と同じであることを確かめる
        for s in COINS:
            ev, _ = lc.count(data[s], s, p)
            a = ev[["side", "day", "kind"]].astype(str).sort_values(["side", "day"]).values.tolist()
            b = signals(data[s], s, p)[["side", "day", "kind"]].astype(str).sort_values(["side", "day"]).values.tolist()
            assert a == b, f"シグナルが件数確認と一致しない: {s} {p}"
    fr = load_fr(cache, info)
    res = {}
    for p in [BASE] + PLATEAU:
        sig, t = trades_for(data, info, fr, p)
        t, eq, ruined = account(t, data)
        res[tuple(p.values())] = (p, sig, t, eq, ruined)
    print("## 合格条件と主要な項目 (トレードごとの bp は名目に対する値。月次・DD は日次の評価額)")
    print("| 区分 | B | H | m | 件数 | 平均ネット (bp) | t | 勝率 | 価格 − コスト (bp) | 5 分割 | 合計 | MaxDD | 最悪日 | 月次中央値 | 月 10 万円の原資 |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for k, (p, sig, t, eq, ruined) in res.items():
        print(line("本体" if p == BASE else "台地", p, summary(t, eq)) + (f" 破綻 {ruined}" if ruined else ""))
    p, sig, t, eq, ruined = res[tuple(BASE.values())]
    s = summary(t, eq)
    plat = [summary(r[2], r[3])["mean"] for k, r in res.items() if r[0] != BASE]
    ok = [s["n"] >= 30, s["mean"] > 0 and s["t"] >= 2.0, s["pmc"] > 0, s["splits_pos"] >= 3, all(v > 0 for v in plat)]
    print("\n## 合格条件 (固定ファイル §7) への当てはめ")
    print(f"1. n ≥ 30: {s['n']} → {'○' if ok[0] else '×'}")
    print(f"2. 平均ネット > 0 かつ t ≥ 2.0: {s['mean']:+.2f} bp、t {s['t']:.2f} → {'○' if ok[1] else '×'}")
    print(f"3. 価格 − コスト > 0: {s['pmc']:+.2f} bp → {'○' if ok[2] else '×'}")
    print(f"4. 5 分割のうち 3/5 以上がプラス: {s['splits_pos']}/5 → {'○' if ok[3] else '×'}")
    print(f"5. 台地 6 通りすべてで平均ネット > 0: " + " / ".join(f"{v:+.2f}" for v in plat) + f" → {'○' if ok[4] else '×'}")
    print(f"判定: {'合格' if all(ok) else '不合格'} ({sum(ok)}/5)")
    print(f"\n## 本体の詳細")
    print(f"- 分解 (bp/件): 価格 {s['price']:+.2f} / FR {s['fr']:+.2f} / コスト {s['cost']:.2f}; 最悪のトレード {s['worst_trade']:+.1f} bp")
    print(f"- 月次 (日次の評価額の暦の月末、{s['months']} か月): 中央値 {s['med']:+.2f}%、平均 {s['mmean']:+.2f}%、最悪 {s['mworst']:+.2f}%")
    print(f"- 名目 / 資金: 平均 {(t.N / t.E_in).mean():.3f} 倍、中央値 {(t.N / t.E_in).median():.3f} 倍、"
          f"名目が上限 5E/3 に当たった件数 {int((RISK / t.d > CAP).sum())}; 建てた時点ですでに損切りを越えていた件数 {int(t.beyond.fillna(False).sum())}")
    print(f"- 手仕舞いの内訳: 時間 {int((t.kind == 'time').sum())}、損切り {int((t.kind == 'stop').sum())}、ロスカット {int((t.kind == 'liq').sum())}")
    sg = sig[sig.kind == "signal"]
    print(f"- シグナル {len(sg)}: 建てた {len(t)}、保有中で無視 {int(sg.skipped_busy.sum())}、損切りが遠すぎて見送り {int(sg.too_wide.sum())}、"
          f"封印で見送り {int(sg.sealed.sum())}、データの末尾で見送り {int(sg.no_data.sum())}; 両側同時 {int((sig.kind == 'both').sum())}、ブレイク定着 {int((sig.kind == 'breakout').sum())}")
    lq = t[t.kind == "liq"]
    if len(lq):
        print("- ロスカットの一覧:")
        print("  " + lq[["entry_t", "exit_t", "coin", "side", "venue", "entry_px", "liq_px", "d", "gap"]].to_string(index=False).replace("\n", "\n  "))
    print("\n## 内訳 (bp/件)")
    for col in ("coin", "side", "venue"):
        for k, g in t.groupby(col):
            q = tstats(g.net)
            print(f"- {col}={k}: 件数 {q['n']}、平均ネット {q['mean']:+.2f}、t {q.get('t', float('nan')):.2f}、勝率 {q['win']:.1f}%、"
                  f"価格 − コスト {(g.price - g.cost).mean()*1e4:+.2f}")
    print("\n## 期間を分けた成績 (README ルール 8)")
    for nm, g in (("2018-01〜2019-12", t[t.entry_t < SPLIT]), ("2020-01〜2024-06", t[t.entry_t >= SPLIT])):
        if len(g) < 2:
            print(f"- {nm}: 件数 {len(g)}")
            continue
        q = tstats(g.net)
        e = eq[eq.index < SPLIT] if nm.startswith("2018") else eq[eq.index >= SPLIT]
        e = e / e.iloc[0] * E0 if len(e) else e
        mr = monthly(e) if len(e) else pd.Series(dtype=float)
        print(f"- {nm}: 件数 {q['n']}、平均ネット {q['mean']:+.2f} bp、t {q['t']:.2f}、価格 − コスト {(g.price - g.cost).mean()*1e4:+.2f} bp、"
              f"MaxDD {mdd(e)*100:.1f}%、月次中央値 {mr.median()*100:+.2f}%")
    print("\n## 年別")
    for y, g in t.groupby(t.entry_t.dt.year):
        print(f"- {y}: 件数 {len(g)}、平均ネット {g.net.mean()*1e4:+.2f} bp")
    tues = pd.date_range("2018-01-02", "2024-06-25", freq="W-TUE", tz="UTC")
    lw = weekly_from_daily(eq, tues)
    b = pd.read_csv("data/batch1_returns.csv")
    b = b[b.strategy == "B1-03"]
    b = pd.Series(b.net_return.values, index=pd.to_datetime(b.date, utc=True))
    j = pd.concat({"L1": lw, "B1": b}, axis=1, join="inner").dropna()
    print(f"\n## 重なり (週次、火曜起点)")
    print(f"- B1-03 (共通 {len(j)} 週): 相関 {j.L1.corr(j.B1):.3f}; MaxDD L1 {mdd((1+j.L1).cumprod())*100:.2f}% / B1-03 {mdd((1+j.B1).cumprod())*100:.2f}% / "
          f"50/50 {mdd((1+0.5*j.L1+0.5*j.B1).cumprod())*100:.2f}%")
    e = pd.read_csv("data/f1_equity_BTCUSDT.csv", parse_dates=["date"]).set_index("date").equity.sort_index()
    f = e / e.shift(1).fillna(100_000.0) - 1  # X1 (承認済み) と同じ週次化: 日次リターンを [火曜, 翌火曜) で複利
    f.index = f.index.tz_localize("UTC")
    fw = pd.Series({w: (1 + f[(f.index >= w) & (f.index < w + 7 * DAY)]).prod() - 1 for w in lw.index if w >= f.index[0]})
    j = pd.concat({"L1": lw, "F1": fw}, axis=1, join="inner").dropna()
    print(f"- F1 BTC (共通 {len(j)} 週): 相関 {j.L1.corr(j.F1):.3f}; MaxDD L1 {mdd((1+j.L1).cumprod())*100:.2f}% / F1 {mdd((1+j.F1).cumprod())*100:.2f}% / "
          f"50/50 {mdd((1+0.5*j.L1+0.5*j.F1).cumprod())*100:.2f}%")
    print("\n比較の基準 (日次の評価額の暦の月末ベース、T-025): F1 約 2,767 万円 (月次中央値 +0.361%、MaxDD −1.26%)、"
          "B1-03 約 464 万円 (読み替え後の月次中央値 約 +2.16%、MaxDD −32.4%)")
    for k, (p, sig, t, eq, ruined) in res.items():
        tag = f"B{p['B']}-H{p['H']}-m{p['m']}"
        t.to_csv(f"results/L1-trades-{tag}.csv", index=False)
        eq.to_csv(f"results/L1-equity-{tag}.csv", header=["equity"])


if __name__ == "__main__":
    main()
