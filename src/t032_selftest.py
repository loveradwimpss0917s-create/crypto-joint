"""【Claude】T-032 の封印経路 (--open-seal) を、合成データだけで最後まで動かす確認。

t012.fetch を合成の zip を返す関数に置き換えるので、通信はしない。実際の封印期間のデータは使わない。
実行: python3 -B -I src/t032_selftest.py
"""
import contextlib
import importlib.util
import io
import os
import re
import sys
import tempfile
import zipfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("t032", os.path.join(HERE, "t032_b103_sealed.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
END = pd.Timestamp("2026-10-27", tz="UTC")
DELIST = pd.Timestamp("2025-05-21", tz="UTC")   # 合成: EOS はこの日で終わる
FULL = pd.date_range("2024-05-01", "2026-10-31", freq="D", tz="UTC")
WALK = {c: 100 * np.exp(np.cumsum(np.random.default_rng(i).normal(0, .04, len(FULL) + 1)))
        for i, c in enumerate(m.t012.COINS)}


def fake(drop_fr=(), drop_kl=(), jitter=5):
    def fetch(url):
        assert url.startswith(m.t012.S3)
        kind, sym, y, mo = re.search(
            r"/monthly/(klines|fundingRate)/(\w+)/.*-(\d{4})-(\d{2})\.zip$", url).groups()
        c = sym[:-4]
        lines = ["header,x"]
        for i, d in enumerate(FULL):
            if (d.year, d.month) != (int(y), int(mo)) or (c == "EOS" and d > DELIST) or (kind == "klines" and (c, d) in drop_kl):
                continue
            ms = int(d.timestamp() * 1000)
            if kind == "klines":
                lines.append(f"{ms},{WALK[c][i]},0,0,{WALK[c][i + 1]},0")
            else:
                for h in (0, 8, 16):
                    if (c, d + pd.Timedelta(hours=h)) not in drop_fr and not (c == "EOS" and d == DELIST and h > 0):
                        lines.append(f"{ms + h * 3_600_000 + (jitter if h else 0)},8,0.0001")
        if len(lines) == 1:
            raise m.t012.urllib.error.HTTPError(url, 404, "nf", None, None)
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("a.csv", "\n".join(lines))
        return b.getvalue()
    return fetch


def go(**kw):
    m.t012.fetch = fake(**kw)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            m.main()
        except (RuntimeError, SystemExit, AssertionError) as e:
            return f"停止: {e}", buf.getvalue()
    return "完了", buf.getvalue()


def ok(name, cond, info=""):
    print(("合格" if cond else "不合格"), name, info)
    if not cond:
        sys.exit(1)


sys.argv = ["x", "--open-seal"]
with tempfile.TemporaryDirectory() as tmp:
    m.OUT = os.path.join(tmp, "o.csv")
    T = lambda s: pd.Timestamp(s, tz="UTC")
    for name, kw in {
        "最終日 10-26 の FR が全部欠ける": dict(drop_fr={("BTC", T("2026-10-26 08:00")), ("BTC", T("2026-10-26 16:00")), ("BTC", T("2026-10-27"))}),
        "10-27 00:00 の決済だけ欠ける": dict(drop_fr={("BTC", T("2026-10-27"))}),
        "途中の 1 決済だけ欠ける": dict(drop_fr={("FIL", T("2025-02-03 08:00"))}),
    }.items():
        st, out = go(**kw)
        ok(name + " → 停止し、成績も結果ファイルも出さない", st.startswith("停止") and "判定" not in out and not os.path.exists(m.OUT), st)
    m.t012.fetch = fake()
    with contextlib.redirect_stdout(io.StringIO()):
        kl, fr = m.load("2024-05", "2026-10", cut=END)
    ok("10-27 より後の日足・FR を捨て、10-27 は始値だけ残る",
       all(v.index.max() <= END for c, v in kl.items()) and kl["BTC"].index.max() == END and fr["BTC"].index.max() == END
       and np.isnan(kl["BTC"].close.iloc[-1]) and np.isfinite(kl["BTC"].open.iloc[-1]))
    st, out = go(drop_kl={("ADA", T("2025-02-03")), ("ADA", T("2025-02-04"))})
    ok("日足の途中の欠けは日付を表示し、元のルールで計算を続ける", st == "完了" and "日足の途中の欠け ADA (2 日): 2025-02-03, 2025-02-04" in out, st)
    os.remove(m.OUT)
    st, out = go()
    ok("欠けのないデータは最後まで動く", st == "完了" and "判定 (優位性):" in out and os.path.exists(m.OUT), st)
    miss = next(x for x in out.splitlines() if "ファイルなし EOS 日足" in x)
    want = [f"{p.year}-{p.month:02d}" for p in pd.period_range("2025-06", "2026-10", freq="M")]
    ok("欠けた月をすべて列挙する", miss.endswith(", ".join(want)))
    w = pd.read_csv(m.OUT, header=[0, 1], index_col=0)
    ok("121 週、最初 2024-07-02、最後 2026-10-20", len(w) == 121 and w.index[0].startswith("2024-07-02") and w.index[-1].startswith("2026-10-20"))
    st, out = go()
    ok("結果ファイルがあれば 2 回目は動かない", st.startswith("停止") and out == "", st)
m30, z = 1e-3, 1e-9
ok("判定の線", [m.verdict(*a) for a in ((m30, 1.645, z, z), (m30, 1.644, z, z), (m30, 3, -z, z), (m30, 3, z, 0), (0, 0, z, z))]
   == ["あり", "不明", "不明", "不明", "なし"])
