#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MSCI 룰북·자료 받아오기 (수동 실행용)
  - MSCI 방법론 페이지에서 GIMI(Global Investable Market Indexes) 방법론 PDF 를 찾아 텍스트로 저장
  - iShares EWY(MSCI Korea 추종 ETF) 보유 종목 CSV 저장 → 현재 MSCI Korea 구성 종목 근사
결과: output/msci/ (gimi.txt, links.txt, ewy_holdings.csv, log.txt)
"""
import os, re, subprocess, sys
import requests

OUT = os.path.join(os.getenv("OUT_DIR", "output"), "msci")
os.makedirs(OUT, exist_ok=True)
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept-Language": "en-US,en;q=0.9"}
LOG = []


def log(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); LOG.append(s)


def get(u, **kw):
    try:
        r = requests.get(u, headers=UA, timeout=60, **kw)
        log(r.status_code, len(r.content), u)
        return r
    except Exception as e:
        log("ERR", type(e).__name__, u)
        return None


def pdf_text(content, name):
    p = os.path.join(OUT, name + ".pdf")
    open(p, "wb").write(content)
    subprocess.run(["pdftotext", "-layout", p, os.path.join(OUT, name + ".txt")], check=False)
    os.remove(p)


def main():
    links = set()
    for u in ["https://www.msci.com/indexes/index-resources/index-methodology",
              "https://www.msci.com/index-methodology",
              "https://www.msci.com/our-solutions/indexes/index-methodology"]:
        r = get(u)
        if r is not None and r.ok:
            for m in re.finditer(r'href="([^"]+)"', r.text):
                h = m.group(1)
                if ".pdf" in h.lower() or "methodology" in h.lower() or "documents" in h.lower():
                    links.add(h if h.startswith("http") else "https://www.msci.com" + h)
    open(os.path.join(OUT, "links.txt"), "w").write("\n".join(sorted(links)))
    cand = [l for l in links if re.search(r"(GIMI|Global_Investable_Market_Index|Global Investable Market Index|global-investable-market)", l, re.I)]
    cand = ["https://www.msci.com/index/methodology/latest/GIMI"] + cand
    cand += ["https://www.msci.com/eqb/methodology/meth_docs/MSCI_GIMIMethodology.pdf",
             "https://www.msci.com/documents/10199/4a8a1d5e-56e3-4c58-8a1f-3a6ea3b0b5c2",
             "https://www.msci.com/indexes/documents/methodology/2_MSCI_Global_Investable_Market_Indexes_Methodology.pdf"]
    got = False
    for u in cand:
        r = get(u, allow_redirects=True)
        if r is not None and r.ok and r.content[:4] == b"%PDF":
            pdf_text(r.content, "gimi"); log("GIMI saved from", u); got = True; break
    if not got:
        log("GIMI PDF not found; see links.txt")
    # 최근 방법론 변경 요약(2026년 7월)
    r = get("https://www.msci.com/eqb/methodology/meth_docs/MSCI_Jul26_GIMIMethod_Summary.pdf")
    if r is not None and r.ok and r.content[:4] == b"%PDF":
        pdf_text(r.content, "gimi_jul26_summary")
    # EWY 보유 종목
    r = get("https://www.ishares.com/us/products/239681/ishares-msci-south-korea-capped-etf/1467271812596.ajax?fileType=csv&fileName=EWY_holdings&dataType=fund")
    if r is not None and r.ok and len(r.content) > 1000:
        open(os.path.join(OUT, "ewy_holdings.csv"), "wb").write(r.content)
    open(os.path.join(OUT, "log.txt"), "w").write("\n".join(LOG))


if __name__ == "__main__":
    main()
