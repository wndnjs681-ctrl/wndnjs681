#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""output/msci/reviews/*.txt 에서 MSCI KOREA INDEX 편입·편출 이름과 발표일을 뽑는다 → output/msci/events.json"""
import glob, json, os, re

D = os.path.join("output", "msci", "reviews")
MO = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                  "September", "October", "November", "December"], 1)}


def parse(path):
    L = open(path, encoding="utf-8", errors="ignore").read().splitlines()
    ann = None
    for l in L:
        m = re.search(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s*(20\d\d)", l)
        if m:
            ann = f"{m.group(3)}-{MO[m.group(1)]:02d}-{int(m.group(2)):02d}"; break
    add, dele = [], []
    i = next((k for k, l in enumerate(L) if re.fullmatch(r"\s*MSCI KOREA INDEX\s*", l)), None)
    if i is None:
        return ann, None, None
    hdr = L[i + 1]
    cut = hdr.find("Deletions")
    for l in L[i + 2:]:
        s = l.strip()
        if re.match(r"MSCI [A-Z ]+INDEX", s):
            break
        if not s or s.startswith("Page ") or "©" in l or "MSCI Global" in l:
            continue
        if s.startswith("Additions") and "Deletions" in s:
            cut = l.find("Deletions"); continue
        if re.fullmatch(r"[A-Z ,]*(AMERICAS|EUROPE|ASIA|PACIFIC|MIDDLE EAST|AFRICA)[A-Z ,]*", s):
            break
        a, d = l[:cut].strip(), l[cut:].strip()
        # 왼쪽 칸이 밀린 경우: 두 칸 이상 공백으로 나눈다
        if a and len(a) > 0 and not d:
            parts = re.split(r"\s{2,}", a)
            if len(parts) == 2:
                a, d = parts
        if a and a != "None":
            add.append(a)
        if d and d != "None":
            dele.append(d)
    return ann, add, dele


def main():
    ev = []
    for p in sorted(glob.glob(os.path.join(D, "20??-??.txt"))):
        rv = os.path.basename(p)[:7]
        ann, a, d = parse(p)
        ev.append({"rv": rv, "ann": ann, "in": a, "out": d})
        print(rv, ann, "None" if a is None else f"+{len(a)} -{len(d)}")
    json.dump(ev, open(os.path.join("output", "msci", "events.json"), "w"), ensure_ascii=False, indent=0)


if __name__ == "__main__":
    main()
