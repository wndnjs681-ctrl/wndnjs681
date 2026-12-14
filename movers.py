#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
당일(직전 거래일) 급등주 — 국내·미국 각 10개 + 급등 이유를 찾을 단서(뉴스 헤드라인 · 국내 공시)
  국내: FinanceDataReader KRX 전 종목 시세(우선주·스팩·코넥스 제외, 거래대금 30억 이상)
  미국: output/market_index.json 의 ussc(미국 전 종목, us-extra 가 06:35 KST 에 갱신)
        시가총액 3억 달러 이상 · 주가 2달러 이상 · 거래대금 1천만 달러 이상 · 스팩 제외
  뉴스: 구글 뉴스 RSS(종목명/티커 검색, 최근 3일) · 공시: OpenDART 공시 목록(거래일 당일~오늘)
결과: output/movers.json (아침 보고 작업이 읽어 한국어로 정리)
"""
import json, os, re, time, html
from datetime import datetime, timedelta, timezone
import xml.etree.ElementTree as ET
from urllib.parse import quote
import requests

OUT = os.getenv("OUT_DIR", "output")
KST = timezone(timedelta(hours=9))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
DART_KEY = os.getenv("DART_API_KEY", "").strip()
N = int(os.getenv("MOVERS_N", "10"))
LOG = {}


def news(q, lang):
    hl = {"ko": "hl=ko&gl=KR&ceid=KR:ko", "en": "hl=en-US&gl=US&ceid=US:en"}[lang]
    u = f"https://news.google.com/rss/search?q={quote(q + ' when:3d')}&{hl}"
    try:
        r = requests.get(u, headers=UA, timeout=20)
        if r.status_code != 200:
            LOG.setdefault("news_err", []).append(r.status_code); return []
        out = []
        for it in ET.fromstring(r.content).iter("item"):
            t = html.unescape(it.findtext("title") or "").strip()
            src = (it.findtext("source") or "").strip()
            if src and t.endswith(" - " + src):
                t = t[: -len(src) - 3]
            pd = it.findtext("pubDate") or ""
            try:
                d = datetime.strptime(pd[:25], "%a, %d %b %Y %H:%M:%S").replace(tzinfo=timezone.utc).astimezone(KST).strftime("%m-%d %H:%M")
            except Exception:
                d = ""
            out.append({"t": t, "src": src, "d": d, "url": it.findtext("link") or ""})
            if len(out) >= 6:
                break
        return out
    except Exception as e:
        LOG.setdefault("news_err", []).append(type(e).__name__); return []


def dart_by_code(bgn):
    """bgn(YYYYMMDD)~오늘 국내 공시 전체 → {종목코드: [공시]}"""
    m = {}
    if not DART_KEY:
        return m
    end = datetime.now(KST).strftime("%Y%m%d")
    pg, tot = 1, 1
    while pg <= tot and pg <= 60:
        try:
            j = requests.get("https://opendart.fss.or.kr/api/list.json", timeout=25,
                             params={"crtfc_key": DART_KEY, "bgn_de": bgn, "end_de": end, "page_no": pg, "page_count": 100}).json()
        except Exception as e:
            LOG["dart_err"] = type(e).__name__; break
        if j.get("status") != "000":
            LOG["dart_status"] = j.get("status"); break
        tot = int(j.get("total_page") or 1)
        for x in j.get("list") or []:
            c = (x.get("stock_code") or "").strip()
            if c:
                rd = x.get("rcept_dt", "")
                m.setdefault(c, []).append({"t": re.sub(r"\s+", " ", x.get("report_nm", "")).strip(), "d": f"{rd[4:6]}-{rd[6:]}",
                                            "by": x.get("flr_nm", ""), "url": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + x.get("rcept_no", "")})
        pg += 1
        time.sleep(0.15)
    LOG["dart_pages"] = pg - 1
    return m


def kr_chg(c):
    """국내 가격제한폭은 ±30%(기준가 대비). 스크리너 시세의 전일 종가가 공식 기준가와 조금 달라 30%를 넘게 계산되는 경우가 있어 30%로 맞춘다."""
    return round(max(-30.0, min(30.0, c)), 2)


def kr():
    try:
        return kr_krx()
    except Exception as e:
        LOG["krx_err"] = f"{type(e).__name__}: {e}"[:120]
        return kr_fallback()


def kr_krx():
    import FinanceDataReader as fdr
    df = None
    for _ in range(3):
        try:
            df = fdr.StockListing("KRX"); break
        except Exception as e:
            LOG["krx_err"] = f"{type(e).__name__}: {e}"[:120]; time.sleep(20)
    if df is None:
        raise RuntimeError("KRX 목록 없음")
    miss = {"Code", "Name", "Market", "Amount", "ChagesRatio", "Close", "Marcap"} - set(df.columns)
    if miss:
        raise RuntimeError(f"KRX 목록 칸 없음: {sorted(miss)}")
    try:
        d = fdr.DataReader("005930", (datetime.now(KST) - timedelta(days=10)).strftime("%Y-%m-%d")).index[-1].strftime("%Y-%m-%d")
    except Exception:
        d = ""
    df = df[df["Market"].isin(["KOSPI", "KOSDAQ", "KOSDAQ GLOBAL"])]
    df = df[df["Code"].str.endswith("0") & ~df["Name"].str.contains("스팩|제\\d+호", regex=True)]
    df = df[(df["Amount"] >= 3e9) & (df["ChagesRatio"] > 0)]
    df = df.sort_values("ChagesRatio", ascending=False).head(N)
    dm = dart_by_code(d.replace("-", "") if d else (datetime.now(KST) - timedelta(days=3)).strftime("%Y%m%d"))
    rows = []
    for _, r in df.iterrows():
        rows.append({"code": r["Code"], "name": r["Name"], "mkt": r["Market"], "px": float(r["Close"]), "chg": kr_chg(float(r["ChagesRatio"])), "up": float(r["ChagesRatio"]) >= 29.5,
                     "amt_eok": round(float(r["Amount"]) / 1e8), "mcap_eok": round(float(r["Marcap"]) / 1e8),
                     "dart": dm.get(r["Code"], [])[:6], "news": news(f'"{r["Name"]}"', "ko")})
        time.sleep(0.6)
    return {"d": d, "rows": rows}


def kr_fallback():
    """KRX 목록을 못 받을 때: 스크리너의 국내 종목(output/universe_kr.json, 시총 상위 약 1,300개)으로"""
    u = json.load(open(os.path.join(OUT, "universe_kr.json"), encoding="utf-8"))
    R = [r for r in u["rows"] if not r.get("is_etf") and str(r.get("ticker", "")).endswith("0") and "스팩" not in (r.get("name") or "")
         and (r.get("value") or 0) >= 30 and (r.get("chg1d") or 0) > 0]
    R.sort(key=lambda r: -r["chg1d"])
    d = u.get("date", "")
    dm = dart_by_code(d.replace("-", "") if d else (datetime.now(KST) - timedelta(days=3)).strftime("%Y%m%d"))
    rows = []
    for r in R[:N]:
        rows.append({"code": r["ticker"], "name": r["name"], "mkt": "", "px": r.get("price"), "chg": kr_chg(r["chg1d"]), "up": r["chg1d"] >= 29.5,
                     "amt_eok": round(r.get("value") or 0), "mcap_eok": round(r.get("mcap") or 0), "sec": r.get("sector", ""),
                     "dart": dm.get(r["ticker"], [])[:6], "news": news(f'"{r["name"]}"', "ko")})
        time.sleep(0.6)
    return {"d": d, "rows": rows, "src": "스크리너 국내 종목(시총 상위 약 1,300개) — KRX 전 종목 목록을 받지 못해 대신 사용"}


def us():
    mi = json.load(open(os.path.join(OUT, "market_index.json"), encoding="utf-8"))
    u = mi["ussc"]
    # 직전 미국 거래일(한국 아침 기준 어제, 주말 건너뜀)보다 오래된 자료면 us-extra 가 밀린 것 → 직접 새로 받음
    exp = datetime.now(KST).date() - timedelta(days=1)
    while exp.weekday() >= 5:
        exp -= timedelta(days=1)
    if (u.get("close_d") or "") < exp.isoformat():
        try:
            import us_extra
            v = us_extra.us_all()
            if v and v.get("rows"):
                u = v; LOG["us_refetch"] = v.get("close_d")
        except Exception as e:
            LOG["us_refetch_err"] = f"{type(e).__name__}: {e}"[:120]
    ix = {c: i for i, c in enumerate(u["cols"])}
    g = lambda r, c: r[ix[c]]
    R = [r for r in u["rows"] if (g(r, "chg") or 0) > 0 and (g(r, "mc") or 0) >= 3e8 and (g(r, "px") or 0) >= 2
         and (g(r, "px") or 0) * (g(r, "vol") or 0) >= 1e7 and not g(r, "spac")]
    R.sort(key=lambda r: -g(r, "chg"))
    rows = []
    for r in R[:N]:
        nm = re.sub(r"\s+(Inc\.?|Corp\.?|Corporation|Holdings?|Ltd\.?|plc|Co\.?|Company|Group|Class [A-C].*|Common Stock.*|Ordinary Shares.*|American Depositary.*)$", "",
                    g(r, "n") or "", flags=re.I).split(",")[0].strip()
        sh = nm
        for x, y in (("Pharmaceuticals", "Pharma"), ("Technologies", "Tech"), ("Technology", "Tech"), ("International", "Intl"),
                     ("Therapeutics", "Tx"), ("Biosciences", "Bio"), ("Communications", "Comm"), ("Semiconductor", "Semi"),
                     ("Financial", "Fin."), ("Corporation", ""), ("Incorporated", "")):
            if len(sh) > 18:
                sh = re.sub(r"\b" + x + r"\b", y, sh).strip()
        rows.append({"t": g(r, "t"), "name": g(r, "n"), "short": re.sub(r"\s{2,}", " ", sh).strip(" ,.") or g(r, "t"), "px": g(r, "px"), "chg": round(g(r, "chg"), 2), "mcap_musd": round((g(r, "mc") or 0) / 1e6),
                     "dvol_musd": round((g(r, "px") or 0) * (g(r, "vol") or 0) / 1e6, 1), "sec": g(r, "sec"), "ind": g(r, "ind"),
                     "news": news(f'"{g(r, "t")}" OR "{nm}" stock', "en")})
        time.sleep(0.6)
    return {"d": u.get("close_d", ""), "rows": rows}


KO_NAME = {"MU": "마이크론", "ORCL": "오라클", "NKE": "나이키", "ACN": "액센츄어", "FDX": "페덱스", "NVDA": "엔비디아", "AVGO": "브로드컴",
           "ADBE": "어도비", "COST": "코스트코", "CCL": "카니발", "PAYX": "페이첵스", "CTAS": "신타스", "GIS": "제너럴밀스", "BHP": "BHP",
           "AAPL": "애플", "MSFT": "마이크로소프트", "GOOGL": "알파벳", "AMZN": "아마존", "META": "메타", "TSLA": "테슬라", "AMD": "AMD",
           "TSM": "TSMC", "INTC": "인텔", "QCOM": "퀄컴", "NFLX": "넷플릭스", "JPM": "JP모건", "WMT": "월마트", "LULU": "룰루레몬",
           "MRVL": "마벨", "CRM": "세일즈포스", "SNOW": "스노우플레이크", "KMX": "카맥스", "CAG": "코나그라", "LEN": "레나"}
EARN_MC = float(os.getenv("MOVERS_EARN_MC", "4e10"))      # 일정에 넣을 미국 실적 발표 기업 최소 시총(달러)


def us_earn(a, b):
    """스크리너 실적 일정(market_index.json earn.days)에서 이번 주·다음 주 미국 대형주 실적 발표 — 시총 400억달러 이상, 2000억달러 이상은 ⭐"""
    D = (json.load(open(os.path.join(OUT, "market_index.json"), encoding="utf-8")).get("earn") or {}).get("days") or {}
    today = datetime.now(KST).date().isoformat()
    out = []
    for d, L in D.items():
        if not (a.isoformat() <= d <= b.isoformat()):
            continue
        for x in L:
            mc = x.get("mc") or 0
            if mc < EARN_MC or "." in (x.get("t") or ""):
                continue
            tm = x.get("tm") or ""
            when = "美 장마감 후·한국 다음날 새벽" if tm == "after" else "美 개장 전·한국 당일 밤" if tm == "pre" else ""
            nm = KO_NAME.get(x["t"]) or re.sub(r",?\s+(Inc\.?|Corporation|Corp\.?|Company|Co\.|Ltd\.?|plc|Limited|Holdings?|Group)\b.*$", "", x.get("n") or x["t"]).strip()
            est = f"EPS 예상 {x['est']}" if x.get("est") is not None else ""
            out.append({"d": d, "kst": "", "mk": "us", "cat": "earn", "n": f"{nm} 실적" + (f"({when})" if when else ""),
                        "imp": 3 if mc >= 2e11 else 2, "x": est, "past": d < today, "mc": mc})
    return out


def sched():
    """스크리너 일정 탭(market_index.json cal.ev)에서 이번 주·다음 주(월~일) 중요도 2 이상"""
    ev = json.load(open(os.path.join(OUT, "market_index.json"), encoding="utf-8"))["cal"]["ev"]
    t = datetime.now(KST).date()
    if t.weekday() >= 5:                       # 주말에 돌면 다음 주부터
        t += timedelta(days=7 - t.weekday())
    w1 = t - timedelta(days=t.weekday())
    out = []
    for i in range(2):
        a, b = w1 + timedelta(days=7 * i), w1 + timedelta(days=7 * i + 6)
        E = [{"d": e["d"], "kst": e.get("kst", ""), "mk": e.get("mk", ""), "cat": e.get("cat", ""), "n": e.get("n", ""),
              "imp": e.get("imp", 1), "x": (e.get("x") or "")[:90], "past": e["d"] < datetime.now(KST).date().isoformat()}
             for e in ev if a.isoformat() <= e["d"] <= b.isoformat() and (e.get("imp") or 1) >= 2]
        E += us_earn(a, b)
        E.sort(key=lambda e: (e["d"], e["kst"], -e["imp"]))
        out.append({"from": a.isoformat(), "to": b.isoformat(), "ev": E})
    return {"asof": ev and json.load(open(os.path.join(OUT, "market_index.json"), encoding="utf-8"))["cal"].get("asof", ""), "weeks": out}


def main():
    res = {"asof": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "kr": {}, "us": {}}
    try:
        res["sched"] = sched()
    except Exception as e:
        res["sched"] = {"err": f"{type(e).__name__}: {e}"}
    for k, fn in (("kr", kr), ("us", us)):
        try:
            res[k] = fn()
        except Exception as e:
            import traceback; traceback.print_exc()
            res[k] = {"err": f"{type(e).__name__}: {e}"}
    res["log"] = LOG
    json.dump(res, open(os.path.join(OUT, "movers.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for k in ("kr", "us"):
        print(k, res[k].get("d"), res[k].get("err", ""))
        for r in res[k].get("rows", []):
            print(f'  {r.get("name")} {r["chg"]:+.1f}%  뉴스 {len(r["news"])}  공시 {len(r.get("dart", []))}  | {(r["news"][0]["t"] if r["news"] else "")[:70]}')
    print(LOG)


if __name__ == "__main__":
    main()
