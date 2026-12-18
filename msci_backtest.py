#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MSCI 코리아(Standard) 과거 편입·편출 사례 분석 + 단순 규칙 백테스트 (수동 실행)

입력
  output/msci/events.json      MSCI 정기 리뷰 발표(2008~) 한국 편입·편출 — msci_hist_parse.py
  msci_names.py                영문명 → 종목코드
  output/kr_mcap_ref.json      현재 상장 종목 시총·종가 → 주식 수
  FDR KRX-DELISTING            상장폐지 종목 주식 수
  FDR 일봉(네이버)             2014-06 이후 종가·거래량 (수정주가)
시총 추정 = 수정종가 × 현재(또는 상폐 당시) 주식 수 — 증자·소각이 많았던 종목은 오차가 있다.
결과: output/msci/backtest.json, output/msci/backtest.md
"""
import json, os, sys, time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import FinanceDataReader as fdr

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from msci_names import MAP

OUT = os.path.join("output", "msci")
START = "2014-06-01"
NTOP = int(os.getenv("NTOP", "700"))


def load_universe():
    ref = json.load(open(os.path.join("output", "kr_mcap_ref.json")))["m"]
    sec = {}                                         # code → {sh, name, mkt}
    try:
        desc = fdr.StockListing("KRX-DESC")
        nm = dict(zip(desc["Code"], desc["Name"])); mk = dict(zip(desc["Code"], desc["Market"]))
    except Exception:
        nm, mk = {}, {}
    top = sorted(ref.items(), key=lambda kv: -kv[1][0])[:NTOP]
    for c, (mc, px) in top:
        if px and mc:
            sec[c] = {"sh": mc * 1e8 / px, "n": nm.get(c, c), "mkt": mk.get(c, "KOSPI")}
    for c, (mc, px) in ref.items():                   # 우선주는 본주가 상위면 함께
        if c not in sec and c[:5] + "0" in sec and px:
            sec[c] = {"sh": mc * 1e8 / px, "n": nm.get(c, c), "mkt": mk.get(c[:5] + "0", "KOSPI")}
    dl = fdr.StockListing("KRX-DELISTING")
    dl["DelistingDate"] = pd.to_datetime(dl["DelistingDate"], errors="coerce")
    dl = dl[(dl["DelistingDate"] >= START) & dl["Market"].isin(["KOSPI", "KOSDAQ"])
            & (pd.to_numeric(dl["ListingShares"], errors="coerce") >= 5e6)]
    if "SecuGroup" in dl:
        dl = dl[dl["SecuGroup"].astype(str).str.contains("주권")]
    for _, r in dl.iterrows():
        c = str(r["Symbol"]).zfill(6)
        if c not in sec:
            sec[c] = {"sh": float(r["ListingShares"]), "n": str(r["Name"]), "mkt": r["Market"], "del": str(r["DelistingDate"])[:10]}
    for nmx, c in MAP.items():                        # 사건 종목은 꼭 포함
        if c and not c.startswith("@") and c not in sec and c in ref:
            mc, px = ref[c]
            sec[c] = {"sh": mc * 1e8 / px, "n": nm.get(c, c), "mkt": mk.get(c, "KOSPI")}
    return sec, ref, nm


def fetch(c):
    for i in range(3):
        try:
            d = fdr.DataReader(c, START)
            if d is not None and len(d):
                return c, d[["Close", "Volume"]].astype(float)
            return c, None
        except Exception:
            time.sleep(1 + i)
    return c, None


def company(c, sec):
    if c[-1] != "0" and c[:5] + "0" in sec:
        return c[:5] + "0"
    return c


def main():
    ev = json.load(open(os.path.join(OUT, "events.json")))
    sec, ref, nm = load_universe()
    # 삼성에피스홀딩스 같은 이름 지정 항목
    for k, v in list(MAP.items()):
        if v and v.startswith("@"):
            hit = [c for c, s in sec.items() if s["n"] == v[1:]] or [c for c, n in nm.items() if n == v[1:]]
            MAP[k] = hit[0] if hit else None
    print("종목 수", len(sec), flush=True)
    with ThreadPoolExecutor(12) as ex:
        px = {c: d for c, d in ex.map(fetch, list(sec)) if d is not None}
    print("일봉 받음", len(px), flush=True)
    close = pd.DataFrame({c: d["Close"] for c, d in px.items()}).sort_index()
    vol = pd.DataFrame({c: d["Volume"] for c, d in px.items()}).reindex(close.index)
    close = close[close.index >= START]
    vol = vol.reindex(close.index)
    idx = {m: fdr.DataReader(m, START)["Close"] for m in ("KS11", "KQ11")}
    days = close.index
    sh = pd.Series({c: sec[c]["sh"] for c in close.columns})
    comp = {c: company(c, sec) for c in close.columns}

    def at(d):                                    # d 이하 마지막 거래일
        i = days.searchsorted(pd.Timestamp(d), side="right") - 1
        return i

    def month_end(y, m):
        nx = pd.Timestamp(y + (m == 12), m % 12 + 1, 1)
        return at(nx - pd.Timedelta(days=1))

    def co_mcap(i):                               # 회사 단위 전체 시총(억) — i 번째 거래일 종가
        s = (close.iloc[i] * sh).dropna() / 1e8
        return s.groupby(s.index.map(comp)).sum().sort_values(ascending=False)

    def atv(i, n=63):                             # 최근 n일 평균 거래대금(억)
        lo = max(0, i - n + 1)
        return ((close.iloc[lo:i + 1] * vol.iloc[lo:i + 1]).mean() / 1e8)

    reviews = []
    for e in ev:
        y, m = int(e["rv"][:4]), int(e["rv"][5:])
        pm_y, pm_m = (y, m - 1) if m > 1 else (y - 1, 12)
        if pd.Timestamp(pm_y, pm_m, 28) < days[0] + pd.Timedelta(days=40):
            continue
        if pd.Timestamp(y, m, 1) > days[-1]:
            continue
        ic = month_end(pm_y, pm_m)
        ia = at(e["ann"]) if e.get("ann") else None
        ie = month_end(y, m)
        reviews.append({**e, "ic": ic, "ia": ia, "ie": ie, "y": y, "m": m})
    print("분석 리뷰", len(reviews), reviews[0]["rv"], "~", reviews[-1]["rv"], flush=True)

    # 사건 → 종목코드
    def codes(lst):
        out = []
        for s in lst or []:
            c = MAP.get(s)
            out.append((s, c))
        return out

    # ── 1) 사례 표: 회사 시총 순위·컷오프 대비 배수·유동성·주가 반응 ──
    cases = []
    snap = {}
    for r in reviews:
        mc = co_mcap(r["ic"])
        cum = mc.cumsum() / mc.sum()
        a = atv(r["ic"])
        snap[r["rv"]] = (mc, cum, a)
        for kind in ("in", "out"):
            for s, c in codes(r[kind]):
                row = {"rv": r["rv"], "ann": r.get("ann"), "k": kind, "en": s, "c": c}
                if not c or c not in close.columns:
                    row["miss"] = "시세 없음"; cases.append(row); continue
                cc = comp[c]
                row["n"] = sec[c]["n"]; row["pref"] = cc != c
                if cc in mc.index:
                    row["rank"] = int(list(mc.index).index(cc)) + 1
                    row["mc"] = round(float(mc[cc]))
                    row["cov"] = round(float(cum[cc]) * 100, 1)
                row["atv"] = round(float(a.get(c, np.nan)), 1) if c in a.index else None
                ix = idx["KQ11" if sec[c].get("mkt") == "KOSDAQ" else "KS11"]

                def ret(i0, i1):
                    if i0 is None or i1 is None or i0 < 0 or i1 >= len(days) or i1 <= i0:
                        return None
                    p0, p1 = close[c].iloc[i0], close[c].iloc[i1]
                    if not (np.isfinite(p0) and np.isfinite(p1)) or p0 <= 0:
                        return None
                    d0, d1 = days[i0], days[i1]
                    try:
                        b0 = ix[ix.index <= d0].iloc[-1]; b1 = ix[ix.index <= d1].iloc[-1]
                    except IndexError:
                        return None
                    return round(((p1 / p0) - (b1 / b0)) * 100, 2)
                ia, ie = r["ia"], r["ie"]
                row["pre20"] = ret(ia - 20, ia) if ia is not None else None        # 발표 전 20일
                row["c2a"] = ret(r["ic"], ia) if ia is not None else None          # 기준일→발표
                row["a2e"] = ret(ia, ie) if ia is not None else None               # 발표→적용일
                row["e1"] = ret(ie - 1, ie)                                         # 적용일 당일
                row["post20"] = ret(ie, ie + 20)                                    # 적용 후 20일
                row["post60"] = ret(ie, ie + 60)
                cases.append(row)
    print("사례", len(cases), flush=True)

    # ── 2) 규칙 백테스트 ──
    # 회원(구성 종목) 추정: 첫 리뷰 직전에 coverage 기준 안쪽이면 회원, 이후 공식 편출입으로 갱신.
    # 첫 사건이 '편출'이면 처음부터 회원, '편입'이면 처음엔 비회원. 신규 상장 대형주(배수≥1.8)는 상장 시 편입(조기 편입 규칙).
    first = {}
    for r in reviews:
        for kind in ("in", "out"):
            for s, c in codes(r[kind]):
                if c and c in comp and comp[c] == c:
                    first.setdefault(c, kind)
    grid = []
    best = None
    detail_best = None
    for q in (0.80, 0.83, 0.85, 0.87, 0.90):
        mc0, cum0, _ = snap[reviews[0]["rv"]]
        cut0 = mc0[cum0 >= q].iloc[0]
        M = {c for c in mc0.index if mc0[c] >= cut0}
        M |= {c for c, k in first.items() if k == "out"}
        M -= {c for c, k in first.items() if k == "in"}
        per = []
        seen = set(mc0.index)
        for r in reviews:
            mc, cum, _ = snap[r["rv"]]
            cut = float(mc[cum >= q].iloc[0])
            for c in mc.index:                                   # 신규 상장 조기 편입
                if c not in seen and mc[c] >= 1.8 * cut and first.get(c) != "in":
                    M.add(c)
            seen |= set(mc.index)
            M &= set(mc.index)                                   # 상폐·합병으로 사라진 종목
            ratio = (mc / cut)
            act_in = {comp[c] for _, c in codes(r["in"]) if c and c in comp and comp[c] == c}
            act_out = {comp[c] for _, c in codes(r["out"]) if c and c in comp and comp[c] == c}
            per.append({"rv": r["rv"], "cut": cut, "N": int((mc >= cut).sum()),
                        "ratio": ratio, "M": set(M), "in": act_in, "out": act_out})
            M = (M | act_in) - act_out
        for A in (1.0, 1.2, 1.5, 1.8, 2.0, 2.5):
            for D in (0.4, 0.5, 0.6, 2 / 3, 0.8, 1.0):
                tp_i = fp_i = fn_i = tp_o = fp_o = fn_o = 0
                for p in per:
                    pi = {c for c in p["ratio"].index if c not in p["M"] and p["ratio"][c] >= A}
                    po = {c for c in p["M"] if p["ratio"].get(c, 0) < D}
                    tp_i += len(pi & p["in"]); fp_i += len(pi - p["in"]); fn_i += len(p["in"] - pi)
                    tp_o += len(po & p["out"]); fp_o += len(po - p["out"]); fn_o += len(p["out"] - po)
                f = lambda tp, fp, fn: (tp / (tp + fp) if tp + fp else 0, tp / (tp + fn) if tp + fn else 0)
                pi_, ri_ = f(tp_i, fp_i, fn_i); po_, ro_ = f(tp_o, fp_o, fn_o)
                f1 = lambda p, r: 2 * p * r / (p + r) if p + r else 0
                g = {"q": q, "A": round(A, 2), "D": round(D, 2),
                     "in": {"tp": tp_i, "fp": fp_i, "fn": fn_i, "prec": round(pi_, 3), "rec": round(ri_, 3), "f1": round(f1(pi_, ri_), 3)},
                     "out": {"tp": tp_o, "fp": fp_o, "fn": fn_o, "prec": round(po_, 3), "rec": round(ro_, 3), "f1": round(f1(po_, ro_), 3)}}
                g["score"] = round((g["in"]["f1"] + g["out"]["f1"]) / 2, 3)
                grid.append(g)
                if best is None or g["score"] > best["score"]:
                    best = g; detail_best = (per, A, D)

    # 최적 규칙의 리뷰별 적중 내역
    per, A, D = detail_best
    name = lambda c: sec.get(c, {}).get("n", c)
    rv_rows = []
    for p in per:
        pi = {c for c in p["ratio"].index if c not in p["M"] and p["ratio"][c] >= A}
        po = {c for c in p["M"] if p["ratio"].get(c, 0) < D}
        fmt = lambda S: [f"{name(c)}({p['ratio'].get(c, float('nan')):.2f})" for c in sorted(S, key=lambda c: -p["ratio"].get(c, 0))]
        rv_rows.append({"rv": p["rv"], "cut": round(p["cut"]), "N": p["N"],
                        "in_hit": fmt(pi & p["in"]), "in_miss": fmt(p["in"] - pi), "in_false": fmt(pi - p["in"]),
                        "out_hit": fmt(po & p["out"]), "out_miss": fmt(p["out"] - po), "out_false": fmt(po - p["out"])})

    # ── 3) 요약 통계 ──
    df = pd.DataFrame([c for c in cases if "rank" in c])
    summ = {}
    for k in ("in", "out"):
        d = df[df["k"] == k]
        s = {"n": int(len(d)), "rank_med": float(d["rank"].median()) if len(d) else None,
             "rank_q": [float(x) for x in d["rank"].quantile([.1, .25, .75, .9])] if len(d) else None}
        for col in ("pre20", "c2a", "a2e", "e1", "post20", "post60"):
            x = pd.to_numeric(d[col], errors="coerce").dropna()
            s[col] = {"n": int(len(x)), "mean": round(float(x.mean()), 2) if len(x) else None,
                      "med": round(float(x.median()), 2) if len(x) else None,
                      "win": round(float((x > 0).mean()) * 100, 1) if len(x) else None}
        summ[k] = s
        for per_name, lo, hi in (("2015-2019", "2015", "2019-12"), ("2020-2026", "2020", "2026-12")):
            dd = d[(d["rv"] >= lo) & (d["rv"] <= hi)]
            summ[k][per_name] = {col: round(float(pd.to_numeric(dd[col], errors="coerce").mean()), 2)
                                 for col in ("pre20", "a2e", "e1", "post20")} | {"n": int(len(dd))}

    snaps = {rv: [[c, round(float(v))] for c, v in mc.head(450).items()] for rv, (mc, _, _) in snap.items()}
    atvs = {rv: {c: round(float(v), 1) for c, v in a.dropna().items() if comp.get(c) in set(mc.head(450).index)}
            for rv, (mc, _, a) in snap.items()}
    lst = {c: [str(close[c].first_valid_index())[:10], str(close[c].last_valid_index())[:10]] for c in close.columns}
    json.dump({"snaps": snaps, "atv": atvs, "names": {c: sec[c]["n"] for c in sec}, "life": lst,
               "dates": {r["rv"]: [str(days[r["ic"]])[:10], str(days[r["ia"]])[:10] if r["ia"] is not None else None,
                                   str(days[min(r["ie"], len(days) - 1)])[:10]] for r in reviews}},
              open(os.path.join(OUT, "bt_snap.json"), "w"), ensure_ascii=False)
    res = {"made": time.strftime("%Y-%m-%d %H:%M"), "span": [reviews[0]["rv"], reviews[-1]["rv"]],
           "nreview": len(reviews), "summary": summ, "best": best,
           "grid_top": sorted(grid, key=lambda g: -g["score"])[:15], "reviews": rv_rows, "cases": cases}
    json.dump(res, open(os.path.join(OUT, "backtest.json"), "w"), ensure_ascii=False, indent=1, default=float)
    print(json.dumps({"summary": summ, "best": best}, ensure_ascii=False, indent=1, default=float))


if __name__ == "__main__":
    main()
