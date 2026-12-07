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
for nm, u in [("sa", "https://stockanalysis.com/quote/krx/278540/holdings/"), ("funetf", "https://www.funetf.co.kr/product/etf/view/KR7278540000")]:
    r = tryget(s, u)
    if r is not None and r.ok:
        open(os.path.join(OUT, "probe_" + nm + ".html"), "w").write(r.text)
        t = re.sub(r"<[^>]+>", " ", r.text); t = re.sub(r"\s+", " ", t)
        log("  ", nm, "codes", len(set(re.findall(r"\b\d{6}\b", r.text))), t[:200])
open(os.path.join(OUT, "probe.txt"), "w").write("\n".join(L))
raise SystemExit
# 1) pykrx ETF PDF
try:
    from pykrx import stock
    for d in ["20261204", "20261203"]:
        try:
            df = stock.get_etf_portfolio_deposit_file("278540", d)
            log("pykrx", d, len(df), list(df.columns)[:6], df.head(3).to_string()[:300] if len(df) else "")
            if len(df):
                break
        except Exception as e:
            log("pykrx err", d, type(e).__name__, str(e)[:200])
except Exception as e:
    log("pykrx import", e)
# 2) KRX 직접
try:
    s2 = requests.Session()
    tryget(s2, "https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0201030108")
    r = s2.post("https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd", headers={**UA, "Referer": "https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0201030108"},
                data={"bld": "dbms/MDC/STAT/standard/MDCSTAT05001", "locale": "ko_KR", "trdDd": "20261204", "isuCd": "KR7278540003", "share": "1", "money": "1", "csvxls_isNo": "false"}, timeout=30)
    log("KRX", r.status_code, r.text[:400])
except Exception as e:
    log("KRX err", e)
# 3) 삼성 KODEX 사이트
for u in ["https://www.samsungfund.com/etf/product/view.do?id=2ETFA9", "https://www.samsungfund.com/api/v1/kodex/product/2ETFA9.do"]:
    r = tryget(s, u)
    if r is not None and r.ok:
        log("  ", r.text[:300].replace("\n", " "))
# 4) 미래 TIGER
r = tryget(s, "https://investments.miraeasset.com/tigeretf/ko/product/search/detail/index.do?ksdFund=KR7310970000")
if r is not None and r.ok:
    m = re.findall(r'[^"\']*(?:pdf|PDF|excel|Excel)[^"\']*', r.text)
    log("  tiger links", m[:20])
# 5) 네이버 etfAnalysis 안의 구성 종목 수
r = tryget(s, "https://m.stock.naver.com/api/stock/278540/etfAnalysis")
if r is not None and r.ok:
    j = r.json(); log("  naver keys", list(j.keys()))
    for k, v in j.items():
        if isinstance(v, list):
            log("  ", k, len(v), str(v[:2])[:300])
open(os.path.join(OUT, "probe.txt"), "w").write("\n".join(L))
