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
for u in ["https://www.samsungfund.com/api/v1/kodex/search.do?searchText=278540",
          "https://www.samsungfund.com/api/v1/kodex/product-list.do",
          "https://www.samsungfund.com/etf/search.do?searchText=278540"]:
    r = tryget(s, u)
    if r is not None and r.ok:
        ids = sorted(set(re.findall(r"2ETF[0-9A-Z]{2}", r.text)))
        i = r.text.find("278540")
        log("  ids", len(ids), ids[:80], "| 278540 near:", r.text[max(0, i - 300):i + 100] if i >= 0 else "없음")
r = tryget(s, "https://etf.dws.com/en-gb/LU0292100190-msci-korea-ucits-etf-1c/")
if r is not None and r.ok:
    log("  dws links", sorted(set(re.findall(r'https?://[^"\']*(?:export|constituent|holding)[^"\']*', r.text)))[:10])
BASE = os.getenv("KIS_BASE", "https://openapi.koreainvestment.com:9443")
KEY, SECRET = os.getenv("KIS_APP_KEY", "").strip(), os.getenv("KIS_APP_SECRET", "").strip()
if KEY:
    j = requests.post(BASE + "/oauth2/tokenP", json={"grant_type": "client_credentials", "appkey": KEY, "appsecret": SECRET}, timeout=20).json()
    tok = j.get("access_token")
    if tok:
        U = {}
        for etf in ["278540", "310970", "332940", "156080"]:
            h = {"authorization": "Bearer " + tok, "appkey": KEY, "appsecret": SECRET, "tr_id": "FHKST121600C0", "custtype": "P"}
            r = requests.get(BASE + "/uapi/etfetn/v1/quotations/inquire-component-stock-price", headers=h,
                             params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": etf, "FID_COND_SCR_DIV_CODE": "11216"}, timeout=20)
            o2 = r.json().get("output2") or []
            cs = [x["stck_shrn_iscd"] for x in o2]
            log("KIS", etf, len(cs), cs)
            for c in cs:
                U[c] = U.get(c, 0) + 1
            time.sleep(0.4)
        log("union", len(U))
open(os.path.join(OUT, "probe.txt"), "w").write("\n".join(L))
