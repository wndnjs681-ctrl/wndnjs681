#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MSCI 코리아 예측에 쓸 자료 경로 시험(수동) → output/msci/probe.txt"""
import os, re, json, time
import requests

OUT = os.path.join(os.getenv("OUT_DIR", "output"), "msci")
os.makedirs(OUT, exist_ok=True)
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8"}
L = []


def log(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); L.append(s)


def tryget(s, u, **kw):
    try:
        r = s.get(u, headers=kw.pop("headers", UA), timeout=40, **kw)
        log("GET", r.status_code, len(r.content), r.headers.get("content-type", "")[:40], u)
        return r
    except Exception as e:
        log("ERR", type(e).__name__, u); return None


def flat(html):
    t = re.sub(r"<[^>]+>", " ", html); return re.sub(r"\s+", " ", t)


s = requests.Session()
# FnGuide: 짧은 응답 내용 확인 + Referer 넣고 다시
r = tryget(s, "https://comp.fnguide.com/SVO2/ASP/SVD_Main.asp?pGB=1&gicode=A005930&cID=&MenuYn=Y&ReportGB=&NewMenuID=101&stkGb=701")
if r is not None:
    log("  fnguide body:", r.text[:600].replace("\n", " | "))
# 위즈리포트(네이버 기업정보)
for c in ["005930", "015760"]:
    r = tryget(s, f"https://navercomp.wisereport.co.kr/v2/company/c1010001.aspx?cmp_cd={c}")
    if r is not None:
        t = flat(r.text)
        for k in ["유동주식수", "발행주식수", "외국인지분율", "최대주주"]:
            i = t.find(k); log("  ", k, "→", t[i:i + 140] if i >= 0 else "없음")
# 네이버 메인(UTF-8)
r = tryget(s, "https://finance.naver.com/item/main.naver?code=015760")
if r is not None:
    t = flat(r.text)
    for k in ["상장주식수", "외국인한도주식수", "외국인보유주식수", "외국인소진율"]:
        i = t.find(k); log("  ", k, "→", t[i:i + 90] if i >= 0 else "없음")
# KIS
BASE = os.getenv("KIS_BASE", "https://openapi.koreainvestment.com:9443")
KEY, SECRET = os.getenv("KIS_APP_KEY", "").strip(), os.getenv("KIS_APP_SECRET", "").strip()
if KEY:
    j = requests.post(BASE + "/oauth2/tokenP", json={"grant_type": "client_credentials", "appkey": KEY, "appsecret": SECRET}, timeout=20).json()
    tok = j.get("access_token")
    log("KIS token", bool(tok))
    if tok:
        def kis(path, tr, params):
            h = {"authorization": "Bearer " + tok, "appkey": KEY, "appsecret": SECRET, "tr_id": tr, "custtype": "P"}
            try:
                r = requests.get(BASE + path, headers=h, params=params, timeout=20); return r.json()
            except Exception as e:
                return {"err": str(e)}
        for etf in ["278540", "310970", "156080"]:
            j = kis("/uapi/etfetn/v1/quotations/inquire-component-stock-price", "FHKST121600C0",
                    {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": etf, "FID_COND_SCR_DIV_CODE": "11216"})
            o2 = j.get("output2") or []
            log("ETF", etf, j.get("rt_cd"), j.get("msg1"), "output1", str(j.get("output1"))[:300], "n", len(o2), "first", str(o2[:2])[:500])
            time.sleep(0.3)
        for c in ["005930", "015760", "017670"]:
            j = kis("/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100", {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": c})
            o = j.get("output") or {}
            log("PRICE", c, {k: o.get(k) for k in ["hts_frgn_ehrt", "frgn_hldn_qty", "lstn_stcn", "hts_avls", "stck_prpr", "frgn_ntby_qty"]})
            time.sleep(0.3)
open(os.path.join(OUT, "probe.txt"), "w").write("\n".join(L))
