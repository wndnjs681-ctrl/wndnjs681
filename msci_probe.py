#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MSCI 코리아 예측에 쓸 자료 경로 시험(수동) → output/msci/probe.txt"""
import os, re, json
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
        r = s.get(u, headers=UA, timeout=40, **kw)
        log("GET", r.status_code, len(r.content), r.headers.get("content-type", "")[:40], u)
        return r
    except Exception as e:
        log("ERR", type(e).__name__, u); return None


s = requests.Session()
# 1) iShares EWY
base = "https://www.ishares.com/us/products/239681/ishares-msci-south-korea-capped-etf"
tryget(s, base)
for u in [base + "/1467271812596.ajax?fileType=csv&fileName=EWY_holdings&dataType=fund",
          base + "/1467271812596.ajax?tab=all&fileType=json",
          "https://www.ishares.com/us/products/239681/fund/1467271812596.ajax?fileType=csv&fileName=EWY_holdings&dataType=fund"]:
    r = tryget(s, u)
    if r is not None:
        log("  head:", r.text[:300].replace("\n", " | "))
# 2) FnGuide 삼성전자·한국전력
for g in ["A005930", "A015760"]:
    r = tryget(s, f"https://comp.fnguide.com/SVO2/ASP/SVD_Main.asp?pGB=1&gicode={g}&cID=&MenuYn=Y&ReportGB=&NewMenuID=101&stkGb=701")
    if r is not None:
        t = re.sub(r"<[^>]+>", " ", r.text); t = re.sub(r"\s+", " ", t)
        for k in ["유동주식수", "외국인 보유비중", "발행주식수", "최대주주"]:
            i = t.find(k); log("  ", k, "→", t[i:i + 160] if i >= 0 else "없음")
# 3) 네이버 종목 메인(외국인 한도)
for c in ["005930", "015760", "017670"]:
    r = tryget(s, f"https://finance.naver.com/item/main.naver?code={c}")
    if r is not None:
        t = re.sub(r"<[^>]+>", " ", r.content.decode("euc-kr", "ignore")); t = re.sub(r"\s+", " ", t)
        for k in ["상장주식수", "외국인한도주식수", "외국인보유주식수", "외국인소진율"]:
            i = t.find(k); log("  ", k, "→", t[i:i + 80] if i >= 0 else "없음")
# 4) KR MSCI ETF 찾기
try:
    import FinanceDataReader as fdr
    e = fdr.StockListing("ETF/KR")
    m = e[e["Name"].str.contains("MSCI", case=False, na=False)]
    log(m[["Symbol", "Name"]].to_string()[:2000])
except Exception as ex:
    log("FDR ETF ERR", ex)
open(os.path.join(OUT, "probe.txt"), "w").write("\n".join(L))
