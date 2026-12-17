#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MSCI 과거 정기 리뷰 발표(Standard 지수 편입·편출 목록 PDF)를 받아 텍스트로 저장 — 수동 실행용
결과: output/msci/reviews/<YYYY-MM>.txt, output/msci/reviews/log.txt"""
import os, subprocess, sys
import requests

OUT = os.path.join(os.getenv("OUT_DIR", "output"), "msci", "reviews")
os.makedirs(OUT, exist_ok=True)
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
MON = {2: "Feb", 5: "May", 8: "Aug", 11: "Nov"}
HOSTS = ["https://app2.msci.com/eqb/gimi/stdindex/", "https://www.msci.com/eqb/gimi/stdindex/"]
NAMES = ["MSCI_{m}{y}_STPublicList.pdf", "MSCI_{m}{y}_STPUBLICLIST.pdf", "MSCI_{m}{y}_STPublicList_Final.pdf"]
LOG = []


def main():
    y0 = int(os.getenv("Y0", "2008"))
    for yr in range(y0, 2027):
        for mo, m in MON.items():
            key = f"{yr}-{mo:02d}"
            dst = os.path.join(OUT, key + ".txt")
            if os.path.exists(dst) and os.path.getsize(dst) > 500:
                continue
            ok = False
            for h in HOSTS:
                for n in NAMES:
                    u = h + n.format(m=m, y=str(yr)[2:])
                    try:
                        r = requests.get(u, headers=UA, timeout=60)
                    except Exception as e:
                        LOG.append(f"ERR {type(e).__name__} {u}"); continue
                    LOG.append(f"{r.status_code} {len(r.content)} {u}")
                    if r.ok and r.content[:4] == b"%PDF":
                        p = os.path.join(OUT, key + ".pdf")
                        open(p, "wb").write(r.content)
                        subprocess.run(["pdftotext", "-layout", p, dst], check=False)
                        os.remove(p)
                        ok = True
                        break
                if ok:
                    break
            print(key, "OK" if ok else "없음", flush=True)
    open(os.path.join(OUT, "log.txt"), "w").write("\n".join(LOG))


if __name__ == "__main__":
    main()
