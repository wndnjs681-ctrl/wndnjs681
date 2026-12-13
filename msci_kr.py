#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MSCI 코리아(Standard = 대형+중형) 편입·편출 예측 — MSCI GIMI 방법론(2026년 11월판) 규칙 적용

근거 조항(output/msci/gimi.txt):
  2.2.5   EM 최소 유동성: 신규 12개월·3개월 ATVR 15% 이상, 3개월 거래 빈도 80% 이상
  3.1.2.4 기존 종목 유동성 완충: 12개월 ATVR 10%(15%의 2/3) 이상, 3개월 ATVR 5% 이상, 3개월 거래 빈도 70% 이상
  2.2.6   FIF(외국인 투자 가능 비율) 0.15 이상 (미만이면 유동 시총이 기준의 1.8배 필요)
  2.2.8 / 2.3.6.2 외국인 한도 종목: 외국인 여유분(foreign room) 15% 이상, 15~25%면 FIF × 0.5
  2.2.7   상장 3개월 이상 (대형 공모주는 예외 — 시총 1.8배·유동 시총 1.8×0.5배면 조기 편입)
  3.1.5   크기 완충 구간: 컷오프의 2/3 ~ 1.5배 (시장 급변 '라이트 리밸런싱' 때는 1/2 ~ 1.8배)
  2.3.6.1 신규 편입: 유동 시총 ≥ 컷오프 × 0.5
  3.1.6.2 기존 종목: 유동 시총 ≥ 컷오프 × 0.5 × 2/3
  3.2.1   일일 잠정 컷오프 = 투자 가능 종목을 전체 시총 순으로 세웠을 때 '구간 종목 수' 번째 회사의 전체 시총
  3.1.9   가격 기준일: 리뷰 전달(1·4·7·10월) 마지막 10영업일 중 하루

데이터(추정치):
  시총·주식 수: FinanceDataReader KRX 목록(보통주+우선주를 회사 단위로 합산)
  유동비율·최대주주 지분: 네이버 기업정보(위즈리포트) — MSCI 자체 유동주식 추정과 다를 수 있음
  외국인 보유·소진율: 한국투자증권 시세 API(조회 전용) — 소진율 = 보유 ÷ 한도 → 한도 역산
  거래대금: FinanceDataReader 일봉(종가 × 거래량)
  현재 구성 종목: MSCI Korea 추종 ETF(KODEX MSCI Korea TR)의 구성 종목 — KIS API 는 비중 상위 30개만 주므로
                  나머지는 'MSCI 규칙상 순위 + 최근 공식 편출입'으로 추정(화면에서 직접 고칠 수 있음)
결과: output/market_index.json 의 "msci", 기록 output/msci/hist.json
"""
import json, math, os, re, time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import requests

OUT = os.getenv("OUT_DIR", "output")
KST = timezone(timedelta(hours=9))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept-Language": "ko-KR,ko;q=0.9"}
BASE = os.getenv("KIS_BASE", "https://openapi.koreainvestment.com:9443")
KEY, SECRET = os.getenv("KIS_APP_KEY", "").strip(), os.getenv("KIS_APP_SECRET", "").strip()
TOK_FILE = os.getenv("KIS_TOKEN_FILE", "/tmp/kis_token.json")
NCAND = int(os.getenv("MSCI_NCAND", "220"))           # 시총 상위 몇 개 회사까지 자세히 볼지
ETF = os.getenv("MSCI_ETF", "278540")                  # KODEX MSCI Korea TR

# 최근 공식 편출입(뉴스로 확인된 MSCI 발표) — 이름으로 맞춤. 새 리뷰가 나오면 여기에 더한다.
KNOWN = [
    {"rv": "2026-08", "in": ["LG이노텍"], "out": ["HLB", "LG디스플레이", "포스코인터내셔널", "삼성에피스홀딩스"]},
    {"rv": "2026-11", "in": [], "out": []},
]


def f(v):
    try:
        x = float(str(v).replace(",", ""))
        return x if math.isfinite(x) else None
    except Exception:
        return None


# ── KIS ──
def token():
    try:
        t = json.load(open(TOK_FILE))
        if time.time() - t["at"] < 6 * 3600:
            return t["tok"]
    except Exception:
        pass
    if not KEY:
        return None
    j = requests.post(BASE + "/oauth2/tokenP", json={"grant_type": "client_credentials", "appkey": KEY, "appsecret": SECRET}, timeout=20).json()
    if j.get("access_token"):
        json.dump({"tok": j["access_token"], "at": time.time()}, open(TOK_FILE, "w"))
        return j["access_token"]
    print("KIS 토큰 발급 실패:", {k: v for k, v in j.items() if k != "access_token"})
    return None


def kis(tok, path, tr, params):
    h = {"authorization": "Bearer " + tok, "appkey": KEY, "appsecret": SECRET, "tr_id": tr, "custtype": "P"}
    for k in range(3):
        try:
            r = requests.get(BASE + path, headers=h, params=params, timeout=20)
            j = r.json()
            if j.get("rt_cd") == "0":
                return j
            if "초당" in (j.get("msg1") or ""):
                time.sleep(1); continue
            return j
        except Exception:
            time.sleep(1 + k)
    return {}


def etf_members(tok):
    j = kis(tok, "/uapi/etfetn/v1/quotations/inquire-component-stock-price", "FHKST121600C0",
            {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": ETF, "FID_COND_SCR_DIV_CODE": "11216"})
    o1, o2 = j.get("output1") or {}, j.get("output2") or []
    return [x.get("stck_shrn_iscd") for x in o2 if x.get("stck_shrn_iscd")], int(f(o1.get("etf_cnfg_issu_cnt")) or 0)


def kis_foreign(tok, code):
    j = kis(tok, "/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100", {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
    o = j.get("output") or {}
    ehrt, hold, lst = f(o.get("hts_frgn_ehrt")), f(o.get("frgn_hldn_qty")), f(o.get("lstn_stcn"))
    if ehrt is None or not lst:
        return None
    hp = (hold or 0) / lst * 100
    fol = None
    if ehrt > 0.5 and hp > 0.2 and ehrt - hp > 0.5:            # 소진율이 보유 비율보다 뚜렷이 크면 한도 있는 종목
        fol = round(hp / ehrt * 100, 1)                         # 한도(%) = 보유 ÷ 소진율
    return {"fhold": round(hp, 2), "fexh": ehrt, "fol": fol}


# ── 유동비율(위즈리포트) ──
def float_ratio(code):
    for k in range(3):
        try:
            r = requests.get(f"https://navercomp.wisereport.co.kr/v2/company/c1010001.aspx?cmp_cd={code}", headers=UA, timeout=25)
            t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))
            m = re.search(r"발행주식수/유동비율\s*([\d,]+)\s*주\s*/\s*([\d.]+)\s*%", t)
            mx = re.search(r"최대주주등\s+\d+\s+[\d,]+\s+([\d.]+)", t)
            if m:
                return {"ffr": float(m.group(2)), "major": float(mx.group(1)) if mx else None}
            return None
        except Exception:
            time.sleep(1 + k)
    return None


# ── 거래대금 → ATVR ──
def liquidity(code, shares, fif):
    import FinanceDataReader as fdr
    try:
        d = fdr.DataReader(code, (date.today() - timedelta(days=400)).isoformat())
    except Exception:
        return None
    if d is None or len(d) < 5:
        return None
    d = d[["Close", "Volume"]].dropna()
    d["tv"] = d["Close"] * d["Volume"]
    days = len(d)
    out = {"days": days}
    mt = []
    for per, g in d.groupby(d.index.to_period("M")):
        if len(g) < 5:
            continue
        ffmc = float(g["Close"].iloc[-1]) * shares * (fif or 0)
        if ffmc <= 0:
            continue
        # 월간 거래대금 비율 = 일 거래대금 중앙값 × 거래일 수 ÷ 월말 유동 시총 → 연율화(×12)
        mt.append((str(per), float(g["tv"].median()) * len(g) / ffmc * 12 * 100, float((g["Volume"] > 0).mean() * 100)))
    cur = str(pd.Timestamp(date.today()).to_period("M"))
    full = [m for m in mt if m[0] != cur] or mt                  # 진행 중인 달은 빼고(데이터가 짧음)
    if full:
        out["atvr12"] = round(float(np.mean([m[1] for m in full[-12:]])), 1)
        out["atvr3"] = round(float(np.mean([m[1] for m in full[-3:]])), 1)
        out["fot3"] = round(float(np.mean([m[2] for m in full[-3:]])), 1)
    out["px"] = [[i.strftime("%y%m%d"), round(float(c))] for i, c in zip(d.index[-60:], d["Close"].iloc[-60:])]
    return out


def msci_fif(ffr, fol):
    """MSCI 식 FIF 근사: 유동비율 15% 초과면 5% 단위로 올림, 외국인 한도가 있으면 한도와 비교해 작은 값"""
    if ffr is None:
        return None
    ff = ffr / 100
    if ff > 0.15:
        ff = min(1.0, math.ceil(ff * 20 - 1e-9) / 20)
    if fol is not None:
        ff = min(ff, fol / 100)
    return round(ff, 3)


UFB = False                                               # KRX 목록 대신 참조 파일을 썼는지


def universe_fallback():
    """KRX 전 종목 목록을 못 받을 때: 스크리너가 매일 남기는 시총·종가 참조(output/kr_mcap_ref.json, 우선주 포함)로.
    이름은 스크리너 국내 종목 → 직전 MSCI 자료 순으로 채운다."""
    ref = json.load(open(os.path.join(OUT, "kr_mcap_ref.json")))["m"]
    names, mkts = {}, {}
    try:
        mi = json.load(open(os.path.join(OUT, "market_index.json")))
        for o in (mi.get("msci") or {}).get("co", []):
            for x in o.get("s", []):
                names[x["c"]] = x["n"]; mkts[x["c"]] = o.get("mkt", "")
    except Exception:
        pass
    try:
        for r in json.load(open(os.path.join(OUT, "universe_kr.json"), encoding="utf-8"))["rows"]:
            names[str(r["ticker"])] = r.get("name") or names.get(str(r["ticker"]))
    except Exception:
        pass
    rows = [{"code": c, "name": names.get(c) or names.get(c[:5] + "0", c) + ("우" if c[-1] != "0" and c not in names else ""),
             "mkt": mkts.get(c) or mkts.get(c[:5] + "0", ""), "mcap": (v[0] or 0) * 1e8, "close": v[1] or 0}
            for c, v in ref.items() if v and v[0]]
    u = pd.DataFrame(rows)
    u["shares"] = u["mcap"] / u["close"].where(u["close"] > 0)
    print(f"KRX 목록 실패 → 참조 파일로 대체: {len(u)}종목", flush=True)
    return u


def universe():
    import FinanceDataReader as fdr
    df = None
    for i in range(3):
        try:
            df = fdr.StockListing("KRX")
            if df is not None and len(df) > 500:
                break
        except Exception as e:
            print(f"KRX 목록 실패({i + 1}/3): {type(e).__name__}", flush=True)
        time.sleep(10)
    if df is None or len(df) <= 500:
        global UFB
        UFB = True
        u = universe_fallback()
        u = u[u["mcap"] > 0]
        commons = set(u["code"][u["code"].str[-1] == "0"])
        u["co"] = u["code"].map(lambda c: c if c[-1] == "0" else (c[:5] + "0" if c[:5] + "0" in commons else c))
        return u
    cols = {c.lower(): c for c in df.columns}
    g = lambda *n: next((df[cols[x.lower()]] for x in n if x.lower() in cols), None)
    u = pd.DataFrame({"code": g("Code", "Symbol").astype(str).str.zfill(6), "name": g("Name").astype(str)})
    mk = g("Market")
    u["mkt"] = mk.astype(str) if mk is not None else ""
    mc, st, cl = g("Marcap"), g("Stocks"), g("Close")
    u["mcap"] = pd.to_numeric(mc, errors="coerce") if mc is not None else np.nan
    u["shares"] = pd.to_numeric(st, errors="coerce") if st is not None else np.nan
    u["close"] = pd.to_numeric(cl, errors="coerce") if cl is not None else np.nan
    if not u["mcap"].notna().any():                             # 시총이 빠졌으면 참조 파일로
        ref = json.load(open(os.path.join(OUT, "kr_mcap_ref.json")))["m"]
        u["mcap"] = u["code"].map(lambda c: ref.get(c, [None])[0]) * 1e8
        u["close"] = u["code"].map(lambda c: (ref.get(c, [None, None])[1]))
        u["shares"] = u["mcap"] / u["close"]
    u = u[~u["mkt"].str.upper().str.contains("KONEX")]
    u = u[u["mcap"] > 0]
    # 회사 단위: 우선주(끝자리가 0이 아니거나 영문)는 앞 5자리 + 0 인 보통주 회사에 합침
    commons = set(u["code"][u["code"].str[-1] == "0"])
    u["co"] = u["code"].map(lambda c: c if c[-1] == "0" else (c[:5] + "0" if c[:5] + "0" in commons else c))
    return u


def main():
    p = os.path.join(OUT, "market_index.json")
    mi = json.load(open(p)) if os.path.exists(p) else {}
    u = universe()
    co = u.groupby("co").agg(cmcap=("mcap", "sum")).reset_index()
    co = co.sort_values("cmcap", ascending=False).reset_index(drop=True)
    print(f"KRX {len(u)}종목 · 회사 {len(co)}개 · 1위 {co.iloc[0]['co']} {co.iloc[0]['cmcap'] / 1e12:.0f}조", flush=True)
    tok = token()
    conf, ncnt = (etf_members(tok) if tok else ([], 0))
    print(f"ETF {ETF} 구성 {ncnt}종목 중 확인 {len(conf)}개", flush=True)
    cand_co = list(co["co"].head(NCAND))
    conf_co = {u.set_index("code").loc[c, "co"] for c in conf if c in set(u["code"])}
    for c in conf_co:
        if c not in cand_co:
            cand_co.append(c)
    U = u[u["co"].isin(cand_co)].copy()
    secs = list(U["code"])
    # 유동비율·외국인(보통주 기준, 우선주는 따로 외국인만)
    with ThreadPoolExecutor(4) as ex:
        FR = dict(zip(secs, ex.map(lambda c: float_ratio(c) if c[-1] == "0" else None, secs)))
    FO = {}
    if tok:
        for c in secs:
            FO[c] = kis_foreign(tok, c); time.sleep(0.07)
    rows = []
    for _, r in U.iterrows():
        c = r["code"]
        fr = FR.get(c) or (FR.get(r["co"]) if c != r["co"] else None)
        ffr = fr["ffr"] if fr else None
        if c != r["co"] and ffr is not None:                    # 우선주: 최대주주 몫이 적어 보통주보다 유동비율이 높은 게 보통 → 보통주 값과 90% 중 큰 값
            ffr = max(ffr, 90.0)
        fo = FO.get(c) or {}
        fif = msci_fif(ffr, fo.get("fol"))
        room = round(100 - fo["fexh"], 1) if fo.get("fol") is not None and fo.get("fexh") is not None else None
        adj = 0.5 if room is not None and 15 <= room < 25 else 1.0
        rows.append({"code": c, "co": r["co"], "name": r["name"], "mkt": r["mkt"], "mcap": float(r["mcap"]), "shares": float(r["shares"] or 0),
                     "close": float(r["close"] or 0), "ffr": ffr, "major": fr.get("major") if fr else None, "fif": fif, "adj": adj,
                     "fol": fo.get("fol"), "fhold": fo.get("fhold"), "room": room})
    with ThreadPoolExecutor(6) as ex:
        LQ = list(ex.map(lambda x: liquidity(x["code"], x["shares"], (x["fif"] or 0) * x["adj"]), rows))
    for x, l in zip(rows, LQ):
        x.update({k: v for k, v in (l or {}).items()})
    # 회사 단위로 묶기(대표 종목 = 유동 시총 큰 것, 보통 보통주)
    cos = {}
    for x in rows:
        cos.setdefault(x["co"], []).append(x)
    conf_set = set(conf)
    known_in, known_out = set(), set()
    for k in KNOWN:
        known_in |= set(k["in"]); known_out |= set(k["out"])
    out = []
    for cc, xs in cos.items():
        cm = sum(x["mcap"] for x in xs)
        main_x = max(xs, key=lambda x: x["mcap"] * (x["fif"] or 0))
        secs_o = []
        for x in xs:
            secs_o.append({"c": x["code"], "n": x["name"], "mc": round(x["mcap"] / 1e8), "fif": x["fif"], "adj": x["adj"], "ffr": x["ffr"],
                           "fol": x["fol"], "fh": x["fhold"], "room": x["room"], "a12": x.get("atvr12"), "a3": x.get("atvr3"), "fot": x.get("fot3"),
                           "days": x.get("days"), "in": x["code"] in conf_set})
        out.append({"co": cc, "n": next((x["name"] for x in xs if x["code"] == cc), main_x["name"]), "mkt": main_x["mkt"],
                    "cm": round(cm / 1e8), "major": main_x.get("major"), "px": main_x.get("px"), "s": secs_o,
                    "conf": any(x["code"] in conf_set for x in xs),
                    "kin": main_x["name"] in known_in or cc in known_in, "kout": main_x["name"] in known_out or cc in known_out})
    out.sort(key=lambda o: -o["cm"])
    # 투자 가능 종목(순위 매길 때 쓰는 느슨한 기준 = 기존 종목 완충 기준): FIF ≥ 0.15, 유동성(12M ATVR 10%·3M 5%·빈도 70%)
    # 외국인 여유분 15% 조건은 신규 편입에만 적용(룰북 3.1.2.6) → 순위에선 빼지 않고 화면에서 신규 후보에만 적용
    def elig(o):
        best = max(o["s"], key=lambda x: x["mc"] * (x["fif"] or 0))
        if (best["fif"] or 0) < 0.15:
            return False
        if best["a12"] is not None and (best["a12"] < 10 or (best["a3"] or 0) < 5 or (best["fot"] or 0) < 70):
            return False
        return True
    for o in out:
        o["el"] = elig(o)
    npref = sum(1 for c in conf if c[-1] != "0")
    N = int(os.getenv("MSCI_N", "0")) or max(1, (ncnt or 75) - npref)
    E = [o for o in out if o["el"]]
    cut = E[N - 1]["cm"] if len(E) >= N else None
    # 기록(잠정 컷오프 추이는 화면에서 계산 — 여기선 상위 120 회사 시총만 날짜별로)
    hp = os.path.join(OUT, "msci", "hist.json")
    os.makedirs(os.path.dirname(hp), exist_ok=True)
    try:
        H = json.load(open(hp))
    except Exception:
        H = {}
    day = datetime.now(KST).strftime("%Y-%m-%d")
    H[day] = [[o["co"], o["cm"]] for o in out[:140]]
    for k in sorted(H)[:-260]:
        del H[k]
    json.dump(H, open(hp, "w"), ensure_ascii=False, separators=(",", ":"))
    elset = {o["co"] for o in out if o["el"]}
    hist = []
    for d_, v in sorted(H.items())[-260:]:
        e = sorted([m for c_, m in v if c_ in elset], reverse=True)
        if len(e) >= N:
            hist.append([d_, e[N - 1]])
    mi["msci"] = {"asof": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "etf": ETF, "ncnt": ncnt, "nconf": len(conf),
                  "known": KNOWN, "N": N, "npref": npref, "cut": cut, "co": out, "hist": hist,
                  "src": ("시총·주식 수 스크리너 참조 파일(KRX 목록 실패로 대체)" if UFB else "시총·주식 수 KRX(FinanceDataReader)") + " · 유동비율 네이버 기업정보(위즈리포트) · 외국인 보유/한도 한국투자증권 API · 구성 종목 KODEX MSCI Korea TR(상위 30 확인)"}
    json.dump(mi, open(p, "w"), ensure_ascii=False, separators=(",", ":"))
    print(f"→ msci 구간 종목 수 N={N} · 잠정 컷오프 {(cut or 0) / 1e4:.1f}조 · {len(out)}개 회사 · 확인 구성 {sum(o['conf'] for o in out)} · 크기 {len(json.dumps(mi['msci'])) // 1024}KB", flush=True)


if __name__ == "__main__":
    main()
