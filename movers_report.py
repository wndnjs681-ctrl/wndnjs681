#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
아침 급등주 보고 도우미 — Claude 가 할 일을 '급등 이유 쓰기' 하나로 줄여 비용을 아낀다.

  python3 movers_report.py prep            movers.json → 짧은 입력(prep.txt) 출력. Claude 는 이것만 읽는다.
  python3 movers_report.py build R.json    Claude 가 쓴 이유(R.json)로 보고(report.md)·텔레그램 글(tg.txt)·
                                           대시보드 문서(doc.json)를 만들고, 텔레그램 전송(tg-send 워크플로)까지 요청

R.json 형식(키는 국내 종목코드 / 미국 티커):
  {"kr":{"004310":{"why":"이유 1~2문장","th":["테마"],"flag":"","weak":false}, ...},
   "us":{"VNDA":{"n":"Vanda Pharma","why":"...","th":[],"flag":"","weak":false}, ...},
   "sum":["국내 한 문장","미국 한 문장"], "warn":["주의 한 문장", ...]}
"""
import json, os, re, subprocess, sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
WD = "월화수목금토일"
SRC = os.getenv("MOVERS_JSON", "movers.json")


def md(d):
    try:
        x = date.fromisoformat(d)
        return f"{x.month}/{x.day}"
    except Exception:
        return d or "?"


def mdw(d):
    x = date.fromisoformat(d)
    return f"{x.month}/{x.day}({WD[x.weekday()]})"


def us_title(d):
    try:
        x = date.fromisoformat(d) + timedelta(days=1)
        return f"🇺🇸 미국 {md(d)} 장 (한국 {x.month}/{x.day} 새벽 마감)"
    except Exception:
        return "🇺🇸 미국"


def sched_lines(M):
    S = M.get("sched") or {}
    if S.get("err") or not S.get("weeks"):
        return [("🗓 일정", ["일정 불러오기 실패"])]
    flag = {"kr": "🇰🇷", "us": "🇺🇸"}
    out = []
    for i, w in enumerate(S["weeks"][:2]):
        L = []
        for e in w["ev"]:
            if i == 0 and e.get("past"):
                continue
            tm = ""
            m = re.search(r"(\d{1,2}:\d{2})", e.get("kst") or "")
            if m:
                tm = " " + m.group(1)
            x = (e.get("x") or "")
            x = re.sub(r"\s*·\s*Trade Balance.*$", "", x)
            ex = ""
            m2 = re.search(r"예상\s*([^,)·]+)", x)
            if e.get("cat") == "earn" and e.get("mk") == "us" and x:
                ex = f" ({x})"
            if e.get("cat") == "macro" and m2:
                ex = f" (예상 {m2.group(1).strip()})"
            L.append(f"{'⭐ ' if (e.get('imp') or 0) >= 3 else ''}{mdw(e['d'])} {flag.get(e.get('mk'), '🌐')} {e.get('n', '')}{tm}{ex}")
        a = w["from"] if i else max(w["from"], datetime.now(KST).date().isoformat())
        out.append((f"🗓 {'이번' if i == 0 else '다음'} 주 일정 ({md(a)}~{md(w['to'])})", L or ["중요 일정 없음"]))
    return out


def stale(M):
    """자료가 직전 거래일(평일) 것이 아니면 경고 문구. 공휴일엔 잘못 경고할 수 있음."""
    t = datetime.now(KST).date() - timedelta(days=1)
    while t.weekday() >= 5:
        t -= timedelta(days=1)
    bad = [n for k, n in (("kr", "국내"), ("us", "미국")) if ((M.get(k) or {}).get("d") or "") < t.isoformat()]
    return f"⚠ {'·'.join(bad)} 자료가 최신이 아님(직전 거래일 {md(t.isoformat())} 기대)" if bad else ""


def prep():
    M = json.load(open(SRC, encoding="utf-8"))
    today = datetime.now(KST).date().isoformat()
    P = [f"오늘 {today} · 자료 asof {M.get('asof')}  {stale(M)}"]
    for k in ("kr", "us"):
        B = M.get(k) or {}
        P.append(f"\n## {k} 거래일 {B.get('d')}" + (f" · 대체출처: {B['src']}" if B.get("src") else "") + (f" · 오류: {B['err']}" if B.get("err") else ""))
        for i, r in enumerate(B.get("rows") or [], 1):
            key = r.get("code") or r.get("t")
            nm = r.get("name") if k == "kr" else f"{r.get('short')} ({r.get('name')})"
            amt = f"{r.get('amt_eok')}억" if k == "kr" else f"${r.get('dvol_musd')}M"
            P.append(f"[{key}] {i}. {nm} {r['chg']:+.1f}%{'(상한가)' if r.get('up') else ''} 거래대금 {amt} {r.get('sec') or r.get('ind') or ''}")
            for d in (r.get("dart") or [])[:4]:
                P.append(f"   공시 {d.get('d')} {d.get('t')}")
            for n in (r.get("news") or [])[:5]:
                P.append(f"   뉴스 {n.get('d')} {n.get('t', '')[:110]} ({n.get('src', '')})")
    open("prep.txt", "w", encoding="utf-8").write("\n".join(P))
    print("\n".join(P))


def build(rp):
    M = json.load(open(SRC, encoding="utf-8"))
    R = json.load(open(rp, encoding="utf-8"))
    today = datetime.now(KST).date().isoformat()
    th = Counter()
    doc = {"day": today, "asof": M.get("asof", ""), "v": 1}
    rep = [f"# 🚀 아침 급등주 보고 ({md(today)})"]
    tg = [f"🚀 아침 급등주 보고 ({md(today)})"]
    w = stale(M)
    if w:
        rep.append(w); tg.append(w)
    for k in ("kr", "us"):
        B = M.get(k) or {}
        title = f"🇰🇷 국내 {md(B.get('d'))} 장" if k == "kr" else us_title(B.get("d"))
        rep.append(f"\n## {title}")
        tg.append(f"\n{title}")
        if B.get("src"):
            rep.append(f"※ {B['src']}")
        if B.get("err"):
            rep.append(f"자료 실패: {B['err']}"); tg.append(f"자료 실패: {B['err']}")
            doc[k] = {"d": B.get("d", ""), "src": B.get("src", ""), "err": B["err"], "rows": []}
            continue
        rep += ["", "| 순위 | 종목 | 등락률 | 거래대금 | 급등 이유 |", "|---|---|---|---|---|"]
        rows = []
        for i, r in enumerate(B.get("rows") or [], 1):
            key = r.get("code") or r.get("t")
            x = (R.get(k) or {}).get(key) or {}
            nm = r.get("name") if k == "kr" else (x.get("n") or r.get("short") or r.get("t"))
            why = (x.get("why") or "뚜렷한 재료 기사 없음(수급·테마 추정)").strip()
            amt = f"{r.get('amt_eok'):,}억" if k == "kr" else f"${r.get('dvol_musd')}M"
            fl = f" ⚠{x['flag']}" if x.get("flag") else ""
            pc = f"{r['chg']:+.1f}%" + ("(상한가)" if r.get("up") else "")
            rep.append(f"| {i} | {nm} | {pc} | {amt} | {why}{fl} |")
            tg.append(f"{i}. {nm} {pc} — {why}{fl}")
            for t in x.get("th") or []:
                th[t] += 1
            rows.append({"r": i, "t": key, "n": nm, "chg": r["chg"], "up": bool(r.get("up")), "amt": r.get("amt_eok") if k == "kr" else r.get("dvol_musd"),
                         "mcap": r.get("mcap_eok") if k == "kr" else r.get("mcap_musd"), "sec": (r.get("sec") or "") if k == "kr" else (r.get("ind") or r.get("sec") or ""),
                         "why": why, "th": x.get("th") or [], "flag": x.get("flag") or "", "weak": bool(x.get("weak")),
                         "dart": r.get("dart") or [], "news": [{"t": n.get("t"), "src": n.get("src"), "d": n.get("d"), "u": n.get("url")} for n in (r.get("news") or [])[:3]]})
        doc[k] = {"d": B.get("d", ""), "src": B.get("src", ""), "err": "", "rows": rows}
    doc["themes"] = [{"n": n, "c": c} for n, c in th.most_common()]
    doc["sum"] = R.get("sum") or []
    doc["warn"] = R.get("warn") or []
    rep.append("\n## 📌 요약"); tg.append("\n📌 요약")
    for s in doc["sum"] + ["주의: " + w for w in doc["warn"]]:
        rep.append(f"- {s}"); tg.append(f"• {s}")
    for h, L in sched_lines(M):
        rep.append(f"\n## {h}"); tg.append(f"\n{h}")
        rep += [f"- {l}" for l in L]; tg += L
    open("report.md", "w", encoding="utf-8").write("\n".join(rep))
    open("tg.txt", "w", encoding="utf-8").write("\n".join(tg))
    doc["tg"] = "\n".join(tg)
    json.dump(doc, open("doc.json", "w", encoding="utf-8"), ensure_ascii=False)
    tgs = send(doc["tg"]) if "--send" in sys.argv else "텔레그램: 대시보드 문서의 tg 칸에 저장 → 전달 작업(평일 07:58)이 보냄"
    print("\n".join(rep))
    print("\n---\n" + tgs + "\n대시보드 문서: doc.json (" + os.path.abspath("doc.json") + ")")


def send(text):
    if os.environ.get("MOVERS_DRY"):
        return "텔레그램 전송 생략(MOVERS_DRY 점검 모드)"
    # 텔레그램 전송 요청(GitHub Actions tg-send 워크플로 — 토큰은 저장소 Secrets 에만 있음)
    try:
        body = json.dumps({"ref": "main", "inputs": {"text": text}}, ensure_ascii=False)
        p = subprocess.run(["gh", "api", "-X", "POST", "repos/wndnjs681-ctrl/wndnjs681/actions/workflows/tg-send.yml/dispatches", "--input", "-"],
                           input=body, text=True, capture_output=True, timeout=60)
        tgs = "텔레그램 전송 요청함" if p.returncode == 0 else f"텔레그램 전송 요청 실패({(p.stderr or p.stdout).strip()[:120]})"
    except Exception as e:
        tgs = f"텔레그램 전송 요청 실패({type(e).__name__})"
    return tgs


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "prep":
        prep()
    elif len(sys.argv) >= 3 and sys.argv[1] == "build":
        build(sys.argv[2])
    elif len(sys.argv) >= 3 and sys.argv[1] == "relay":
        # 대시보드 DB 에서 받은 오늘 문서(JSON)의 tg 칸을 텔레그램으로 보낸다. 내용은 출력하지 않는다.
        import datetime
        d = json.load(open(sys.argv[2], encoding="utf-8"))
        d = d.get("data", d) if isinstance(d.get("data"), dict) else d
        today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).strftime("%Y-%m-%d")
        if d.get("day") != today or not d.get("tg"):
            print(f"전달 안 함: 오늘({today}) 보고가 아직 없음(day={d.get('day')}, tg={'있음' if d.get('tg') else '없음'})")
        else:
            print(send(d["tg"]))
    elif len(sys.argv) >= 2 and sys.argv[1] == "send":
        print(send(open("tg.txt", encoding="utf-8").read()))
    else:
        print(__doc__)
