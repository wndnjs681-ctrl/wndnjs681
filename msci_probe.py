#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MSCI 코리아 구성 종목 전체 목록 경로 시험(수동) → output/msci/probe.txt"""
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
        h = dict(UA); h.update(kw.pop("headers", {}))
        r = s.get(u, headers=h, timeout=40, **kw)
        log("GET", r.status_code, len(r.content), r.headers.get("content-type", "")[:40], u)
        return r
    except Exception as e:
        log("ERR", type(e).__name__, u); return None


s = requests.Session()
# DWS Xtrackers MSCI Korea
for u in ["https://etf.dws.com/etfdata/export/GBR/ENG/excel/product/constituent/LU0292100190/",
          "https://etf.dws.com/etfdata/export/DEU/DEU/excel/product/constituent/LU0292100190/"]:
    r = tryget(s, u)
    if r is not None and r.ok:
        log("  head", r.content[:120])
        open(os.path.join(OUT, "dws_korea.xlsx"), "wb").write(r.content)
        break
# iShares UK IKOR (UCITS)
r = tryget(s, "https://www.ishares.com/uk/individual/en/products/251852/ishares-msci-korea-ucits-etf-inc-fund/1506575576011.ajax?fileType=csv&fileName=IKOR_holdings&dataType=fund",
           headers={"Cookie": "investorType=professional; userType=professional"})
if r is not None:
    log("  head", r.text[:200].replace("\n", " | "))
# iShares US with cookie
r = tryget(s, "https://www.ishares.com/us/products/239681/ishares-msci-south-korea-capped-etf/1467271812596.ajax?fileType=csv&fileName=EWY_holdings&dataType=fund",
           headers={"Referer": "https://www.ishares.com/us/products/239681/ishares-msci-south-korea-capped-etf", "Accept": "text/csv,*/*"})
if r is not None:
    log("  head", r.text[:200].replace("\n", " | "))
# 네이버 모바일 ETF
for u in ["https://m.stock.naver.com/api/stock/278540/etfAnalysis", "https://m.stock.naver.com/api/etf/278540/portfolio",
          "https://m.stock.naver.com/api/stock/278540/integration"]:
    r = tryget(s, u)
    if r is not None and r.ok:
        log("  head", r.text[:400].replace("\n", " "))
# KIS 페이지 넘기기
BASE = os.getenv("KIS_BASE", "https://openapi.koreainvestment.com:9443")
KEY, SECRET = os.getenv("KIS_APP_KEY", "").strip(), os.getenv("KIS_APP_SECRET", "").strip()
if KEY:
    j = requests.post(BASE + "/oauth2/tokenP", json={"grant_type": "client_credentials", "appkey": KEY, "appsecret": SECRET}, timeout=20).json()
    tok = j.get("access_token")
    if tok:
        h = {"authorization": "Bearer " + tok, "appkey": KEY, "appsecret": SECRET, "tr_id": "FHKST121600C0", "custtype": "P"}
        allc, cont = [], ""
        for page in range(6):
            hh = dict(h); hh["tr_cont"] = cont
            r = requests.get(BASE + "/uapi/etfetn/v1/quotations/inquire-component-stock-price", headers=hh,
                             params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": "278540", "FID_COND_SCR_DIV_CODE": "11216"}, timeout=20)
            j = r.json(); o2 = j.get("output2") or []
            log("KIS page", page, "tr_cont", r.headers.get("tr_cont"), "n", len(o2), "o1 keys", list((j.get("output1") or {}).keys()))
            allc += [x.get("stck_shrn_iscd") for x in o2]
            if r.headers.get("tr_cont") in ("M", "F"):
                cont = "N"; time.sleep(0.5)
            else:
                break
        log("KIS total", len(allc), len(set(allc)), allc[-5:])
        log("KIS o1", json.dumps(j.get("output1"), ensure_ascii=False)[:800])
open(os.path.join(OUT, "probe.txt"), "w").write("\n".join(L))
