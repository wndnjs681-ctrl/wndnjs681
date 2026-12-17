#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
스크리닝 대시보드용 전 종목 × 다지표 덤프 (GitHub Actions 전용)

국내(KOSPI+KOSDAQ)와 미국(S&P500+NASDAQ100) 전 종목의 일봉을 받아
지표를 계산한 뒤 output/universe_kr.json / universe_us.json 으로 남긴다.

출력 스키마
  { "market","date","generated_at","count",
    "schema": [ {key,label,type,unit,group,better,decimals}, ... ],
    "rows":   [ {ticker,name,...지표...}, ... ] }

지표를 추가하려면 → (1) compute_metrics() 에 한 줄 추가
                     (2) SCHEMA 에 같은 key 로 한 줄 추가
대시보드는 schema 를 읽어 필터 UI 를 스스로 그리므로 화면 수정은 필요 없다.

투자 권유가 아니며 종목 발굴 보조 자료입니다.
"""
import json, os, re, sys, threading, time, traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import FinanceDataReader as fdr

KST = timezone(timedelta(hours=9))
ET = ZoneInfo("America/New_York")

# ── 실행 파라미터 (워크플로 env 로 덮어쓸 수 있음) ─────────────
MIN_CAP_KR = float(os.getenv("MIN_CAP_EOK", "500"))      # 국내 최소 시총(억)
MIN_VAL_KR = float(os.getenv("MIN_VALUE_EOK", "3"))      # 국내 최소 거래대금(억) — 20거래일 평균 기준
KEEP_CAP, KEEP_VAL = 0.9, 0.7                               # 직전 유니버스 종목은 기준의 90%·70% 까지는 남긴다(경계 들락날락 방지)
MCAP_REF = os.path.join("output", "kr_mcap_ref.json")      # 시총이 있는 실행분의 시총·종가 — 리스팅에 시총이 빠졌을 때 쓴다
PREV_KR = set()
MIN_CAP_US = float(os.getenv("MIN_CAP_MUSD", "1000"))    # 미국 최소 시총(백만달러)
MAX_KR     = int(os.getenv("MAX_KR", "2600"))
MAX_US     = int(os.getenv("MAX_US", "1200"))
MIN_BARS   = int(os.getenv("MIN_BARS", "10"))               # 지표 계산 최소 봉 수(신규상장 포함 — 상장 2주면 들어온다)
WORKERS    = int(os.getenv("WORKERS", "10"))
LOOKBACK_D = int(os.getenv("LOOKBACK_DAYS", "560"))      # 달력일 (약 2년 반)
BB_LEN     = int(os.getenv("BB_LEN", "150"))             # 볼린저 기간
BB_K       = float(os.getenv("BB_K", "1.5"))             # 볼린저 표준편차 배수


# ══════════════════════════════════════════════════════════════
# 지표 계산
# ══════════════════════════════════════════════════════════════
def _safe_str(v):
    """NaN/None/실수 등 무엇이 오든 안전한 문자열로 만든다."""
    if v is None:
        return ""
    if isinstance(v, float):
        if not np.isfinite(v):
            return ""
        return str(v)
    t = str(v).strip()
    return "" if t.lower() in ("nan", "none", "-", "<na>") else t


def _r(x, n=2):
    """NaN/inf 를 None 으로 바꾸며 반올림 (JSON 안전)"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return round(v, n) if np.isfinite(v) else None


def obv_series(close, volume):
    return (np.sign(close.diff().fillna(0.0)) * volume).cumsum()


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    out = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    # 하락분이 전혀 없으면 100, 상승분이 전혀 없으면 0 (연속 상한가/하한가 구간)
    out = out.mask((dn == 0) & (up > 0), 100.0)
    out = out.mask((up == 0) & (dn > 0), 0.0)
    return out


def atr_pct(df, n=20):
    h, l, c = df["High"], df["Low"], df["Close"]
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean() / c * 100


def bull_streak(close, open_):
    """마지막 봉부터 거슬러 올라가며 양봉 연속 일수"""
    s = 0
    for i in range(len(close) - 1, -1, -1):
        if close.iloc[i] > open_.iloc[i]:
            s += 1
        else:
            break
    return s


def compute_metrics(df):
    """df: 날짜 오름차순, 컬럼 Open/High/Low/Close/Volume → dict (실패 시 None)"""
    # 최소 30봉 — 상장 몇 달 안 된 대형 신규상장(예: SPCX)도 넣는다. 긴 창 지표는 있는 봉만큼만 쓰거나 비워 둔다.
    if df is None or len(df) < MIN_BARS:
        return None
    df = df.dropna(subset=["Close"])
    if len(df) < MIN_BARS:
        return None

    close, open_ = df["Close"].astype(float), df["Open"].astype(float)
    high, low = df["High"].astype(float), df["Low"].astype(float)
    vol = df["Volume"].astype(float)
    px = float(close.iloc[-1])
    if px <= 0 or vol.iloc[-20:].sum() <= 0:
        return None

    n = len(df)
    m = {}

    # ── 가격 ──────────────────────────────────────────────
    m["price"] = _r(px, 4 if px < 1000 else 1)
    m["chg1d"] = _r(close.iloc[-1] / close.iloc[-2] * 100 - 100)
    m["bars"] = n

    # ── 기간 신고가 / 신저가 ─────────────────────────────
    for w in (20, 60, 120, 252):
        ww = min(w, n)
        hh, ll = float(high.iloc[-ww:].max()), float(low.iloc[-ww:].min())
        gap = (px / hh - 1) * 100 if hh > 0 else np.nan
        m[f"hi_gap{w}"] = _r(gap)     # 현재가가 기간 고점에서 얼마나 눌렸나 (당일 포함)
        # 신고가 갱신 = 당일 고가가 '직전' 기간의 최고 고가 이상 (HTS 신고가와 같은 정의).
        # 종가를 당일 포함 고가와 비교하면 당일 고가를 넘을 수 없어 사실상 항상 False 가 된다.
        prior = high.iloc[-ww:-1]
        m[f"is_hi{w}"] = bool(len(prior) and float(high.iloc[-1]) >= float(prior.max()) - 1e-9)
        if w == 252:
            m["lo_gap252"] = _r((px / ll - 1) * 100 if ll > 0 else np.nan)
            m["hi252"] = _r(hh, 1)
            m["lo252"] = _r(ll, 1)
            rng = hh - ll
            m["pos52"] = _r((px - ll) / rng * 100 if rng > 0 else np.nan, 1)

    # ── 이동평균 ─────────────────────────────────────────
    ma = {}
    for w in (5, 20, 60, 120):
        ma[w] = float(close.iloc[-w:].mean()) if n >= w else np.nan
        m[f"ma{w}"] = _r(ma[w], 1)
        m[f"above_ma{w}"] = bool(np.isfinite(ma[w]) and px > ma[w])
        m[f"disp{w}"] = _r(px / ma[w] * 100 if np.isfinite(ma[w]) and ma[w] > 0 else np.nan, 1)

    got = [ma[w] for w in (5, 20, 60, 120)]
    ok = all(np.isfinite(v) for v in got)
    m["ma_align"] = bool(ok and got[0] > got[1] > got[2] > got[3])      # 정배열
    m["ma_align_rev"] = bool(ok and got[0] < got[1] < got[2] < got[3])  # 역배열
    m["ma_align_s"] = bool(all(np.isfinite(v) for v in got[:3]) and got[0] > got[1] > got[2])  # 단기 정배열
    m["ma_above_cnt"] = int(sum(bool(np.isfinite(v) and px > v) for v in got))
    # 20일선 기울기 (최근 5거래일간 변화율 %)
    if n >= 25:
        prev20 = float(close.iloc[-25:-5].mean())
        m["ma20_slope"] = _r(ma[20] / prev20 * 100 - 100 if prev20 > 0 else np.nan)
    else:
        m["ma20_slope"] = None
    # 골든크로스: 5일선이 20일선을 최근 5거래일 내 상향 돌파
    if n >= 30:
        s5 = close.rolling(5).mean()
        s20 = close.rolling(20).mean()
        d = (s5 - s20).iloc[-6:]
        m["golden_cross"] = bool(d.iloc[0] <= 0 < d.iloc[-1])
    else:
        m["golden_cross"] = False

    # ── 거래량 ───────────────────────────────────────────
    v20 = float(vol.iloc[-21:-1].mean())
    v60 = float(vol.iloc[-61:-1].mean()) if n >= 61 else np.nan
    m["vol_x20"] = _r(vol.iloc[-1] / v20 if v20 > 0 else np.nan)
    m["vol_x60"] = _r(vol.iloc[-1] / v60 if np.isfinite(v60) and v60 > 0 else np.nan)
    # 최근 5일 평균 거래량 / 직전 60일 평균 — 에너지가 붙는 중인지
    m["vol_burst"] = _r(vol.iloc[-5:].mean() / v60 if np.isfinite(v60) and v60 > 0 else np.nan)

    obv = obv_series(close, vol)
    ow = min(252, n)
    rec = obv.iloc[-ow:]
    rngo = float(rec.max() - rec.min())
    m["obv_pos"] = _r((obv.iloc[-1] - rec.min()) / rngo * 100 if rngo > 0 else np.nan, 1)
    m["obv_high"] = bool(obv.iloc[-1] >= rec.max() - 1e-9)
    # 다이버전스: OBV 는 신고가인데 가격은 아직 아님
    m["obv_diverge"] = bool(m["obv_high"] and not m["is_hi252"])

    # ── 모멘텀 ───────────────────────────────────────────
    for w in (5, 20, 60, 120):
        m[f"ret{w}"] = _r(px / close.iloc[-w - 1] * 100 - 100 if n > w else np.nan)
    m["rsi14"] = _r(rsi(close).iloc[-1], 1)
    m["streak_up"] = bull_streak(close, open_)

    # ── 변동성 · 볼린저밴드(BB_LEN, BB_K, 종가) ──────────
    m["atr20"] = _r(atr_pct(df).iloc[-1], 2)
    bl = min(BB_LEN, n)
    mid = float(close.iloc[-bl:].mean())
    sd = float(close.iloc[-bl:].std(ddof=0))
    up, dn = mid + BB_K * sd, mid - BB_K * sd
    m["bb_upper"] = _r(up, 1)
    m["bb_gap"] = _r(px / up * 100 - 100 if up > 0 else np.nan)   # 상한선 대비 % (음수=아래)
    m["bb_width"] = _r((up - dn) / mid * 100 if mid > 0 else np.nan)  # 밴드폭 = 수축 여부
    # %B: 0=하단, 100=상단
    m["bb_pctb"] = _r((px - dn) / (up - dn) * 100 if up > dn else np.nan, 1)

    return m


# ══════════════════════════════════════════════════════════════
# 대시보드가 읽는 지표 사전 — 여기에 추가하면 필터가 자동 생성된다
# type: num | bool   better: high | low | none
# ══════════════════════════════════════════════════════════════
SCHEMA = [
    # 기본
    dict(key="price",  label="종가",         type="num", unit="",   group="기본", better="none", decimals=0),
    dict(key="chg1d",  label="전일대비",     type="num", unit="%",  group="기본", better="high"),
    dict(key="mcap",   label="시가총액",     type="num", unit="억",  group="기본", better="none", decimals=0),
    dict(key="value",  label="거래대금",     type="num", unit="억",  group="기본", better="high", decimals=0),
    # 신고가
    dict(key="hi_gap20",  label="20일 고점대비",  type="num",  unit="%", group="신고가", better="high"),
    dict(key="hi_gap60",  label="60일 고점대비",  type="num",  unit="%", group="신고가", better="high"),
    dict(key="hi_gap120", label="120일 고점대비", type="num",  unit="%", group="신고가", better="high"),
    dict(key="hi_gap252", label="52주 고점대비",  type="num",  unit="%", group="신고가", better="high"),
    dict(key="is_hi20",   label="20일 신고가",    type="bool", unit="",  group="신고가", better="high"),
    dict(key="is_hi60",   label="60일 신고가",    type="bool", unit="",  group="신고가", better="high"),
    dict(key="is_hi120",  label="120일 신고가",   type="bool", unit="",  group="신고가", better="high"),
    dict(key="is_hi252",  label="52주 신고가",    type="bool", unit="",  group="신고가", better="high"),
    dict(key="lo_gap252", label="52주 저점대비",  type="num",  unit="%", group="신고가", better="high"),
    dict(key="pos52",     label="52주 위치",      type="num",  unit="%", group="신고가", better="high", decimals=1),
    # 이동평균
    dict(key="ma_align",     label="정배열(5>20>60>120)", type="bool", unit="",  group="이동평균", better="high"),
    dict(key="ma_align_s",   label="단기 정배열(5>20>60)", type="bool", unit="", group="이동평균", better="high"),
    dict(key="ma_align_rev", label="역배열",              type="bool", unit="",  group="이동평균", better="low"),
    dict(key="ma_above_cnt", label="이평선 위 개수",      type="num",  unit="개", group="이동평균", better="high", decimals=0),
    dict(key="above_ma5",    label="5일선 위",            type="bool", unit="",  group="이동평균", better="high"),
    dict(key="above_ma20",   label="20일선 위",           type="bool", unit="",  group="이동평균", better="high"),
    dict(key="above_ma60",   label="60일선 위",           type="bool", unit="",  group="이동평균", better="high"),
    dict(key="above_ma120",  label="120일선 위",          type="bool", unit="",  group="이동평균", better="high"),
    dict(key="disp20",       label="20일 이격도",         type="num",  unit="%", group="이동평균", better="none", decimals=1),
    dict(key="disp60",       label="60일 이격도",         type="num",  unit="%", group="이동평균", better="none", decimals=1),
    dict(key="ma20_slope",   label="20일선 기울기(5일)",  type="num",  unit="%", group="이동평균", better="high"),
    dict(key="golden_cross", label="골든크로스(5/20)",    type="bool", unit="",  group="이동평균", better="high"),
    # 거래량
    dict(key="vol_x20",     label="거래량배수(20일)",  type="num",  unit="x", group="거래량", better="high"),
    dict(key="vol_x60",     label="거래량배수(60일)",  type="num",  unit="x", group="거래량", better="high"),
    dict(key="vol_burst",   label="5일평균/60일평균",  type="num",  unit="x", group="거래량", better="high"),
    dict(key="obv_pos",     label="OBV 위치",          type="num",  unit="%", group="거래량", better="high", decimals=1),
    dict(key="obv_high",    label="OBV 신고가",        type="bool", unit="",  group="거래량", better="high"),
    dict(key="obv_diverge", label="OBV 다이버전스",    type="bool", unit="",  group="거래량", better="high"),
    # 모멘텀
    dict(key="ret5",      label="5일 수익률",   type="num", unit="%", group="모멘텀", better="high"),
    dict(key="ret20",     label="20일 수익률",  type="num", unit="%", group="모멘텀", better="high"),
    dict(key="ret60",     label="60일 수익률",  type="num", unit="%", group="모멘텀", better="high"),
    dict(key="ret120",    label="120일 수익률", type="num", unit="%", group="모멘텀", better="high"),
    dict(key="rsi14",     label="RSI(14)",      type="num", unit="",  group="모멘텀", better="none", decimals=1),
    dict(key="streak_up", label="연속 양봉",    type="num", unit="일", group="모멘텀", better="high", decimals=0),
    # 변동성 · 밴드
    dict(key="bb_gap",   label=f"BB상한({BB_LEN},{BB_K}) 대비", type="num", unit="%", group="변동성", better="high"),
    dict(key="bb_pctb",  label="%B (밴드 내 위치)",             type="num", unit="%", group="변동성", better="none", decimals=1),
    dict(key="bb_width", label="밴드폭(수축도)",                type="num", unit="%", group="변동성", better="low"),
    dict(key="atr20",    label="ATR(20)",                       type="num", unit="%", group="변동성", better="none"),
    # 밸류에이션 — 적자 종목은 PER 이 비어 있다(음수 PER 은 해석이 불가능해 제외)
    dict(key="per",        label="PER",                type="num", unit="배", group="밸류에이션", better="low",  decimals=1),
    dict(key="fwd_per",    label="선행 PER(NTM)",      type="num", unit="배", group="밸류에이션", better="low",  decimals=1),
    dict(key="pbr",        label="PBR",                type="num", unit="배", group="밸류에이션", better="low",  decimals=2),
    dict(key="roe",        label="ROE",                type="num", unit="%",  group="밸류에이션", better="high", decimals=1),
    dict(key="dvd_yld",    label="배당수익률",          type="num", unit="%",  group="밸류에이션", better="high", decimals=2),
    dict(key="eps_growth", label="EPS 증가율(선행/후행)", type="num", unit="%", group="밸류에이션", better="high", decimals=1),
    dict(key="per_vs_sec", label="업종 대비 PER",       type="num", unit="%",  group="밸류에이션", better="low",  decimals=0),
    dict(key="pbr_vs_sec", label="업종 대비 PBR",       type="num", unit="%",  group="밸류에이션", better="low",  decimals=0),
    dict(key="per_pos",    label="52주 PER 밴드 위치",  type="num", unit="%",  group="밸류에이션", better="low",  decimals=1),
    dict(key="eps",        label="EPS",                type="num", unit="",   group="밸류에이션", better="high", decimals=0),
    dict(key="bps",        label="BPS",                type="num", unit="",   group="밸류에이션", better="high", decimals=0),
    dict(key="fwd_eps",    label="선행 EPS(NTM)",      type="num", unit="",   group="밸류에이션", better="high", decimals=0),
    dict(key="fy1_eps",    label="FY1 EPS(추정)",      type="num", unit="",   group="밸류에이션", better="high", decimals=2),
    dict(key="fy2_eps",    label="FY2 EPS(추정)",      type="num", unit="",   group="밸류에이션", better="high", decimals=2),
    dict(key="fy_end",     label="FY1 결산월",         type="text", unit="",  group="밸류에이션", better="none"),
    dict(key="ntm_partial", label="선행 EPS FY1만",    type="bool", unit="",  group="밸류에이션", better="none"),
    # 이벤트 — 미국만(야후 calendarEvents). 국내는 채움률이 낮아 스키마에서 자동으로 빠진다
    dict(key="is_etf",     label="ETF",                type="bool", unit="",  group="이벤트", better="none"),
    dict(key="earn_days",  label="실적 발표까지(일)",  type="num",  unit="일", group="이벤트", better="none", decimals=0),
    dict(key="earn_date",  label="다음 실적 발표일",   type="text", unit="",  group="이벤트", better="none"),
    dict(key="short_float", label="공매도 잔고(유통 %)", type="num", unit="%", group="이벤트", better="none", decimals=1),
    dict(key="short_dtc",  label="숏 커버 일수",       type="num",  unit="일", group="이벤트", better="none", decimals=1),
]


# ══════════════════════════════════════════════════════════════
# 데이터 수집
# ══════════════════════════════════════════════════════════════
END = (datetime.now(KST) + timedelta(days=1)).strftime("%Y-%m-%d")   # 끝 날짜를 배제하는 소스가 있어 하루 뒤까지


def _us_expected():
    """지금 시점에 나와 있어야 할 미국 마지막 거래일(동부시간 16:05 이후면 오늘, 아니면 직전 평일 — 장은 16:00 마감).
    이보다 늦은 날짜의 봉은 장중 현재가라 쓰지 않는다. 서머타임은 zoneinfo 가 맞춘다."""
    et = datetime.now(ET)
    d = et.date() if (et.hour, et.minute) >= (16, 5) else et.date() - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d
START = (datetime.now(KST) - timedelta(days=LOOKBACK_D)).strftime("%Y-%m-%d")
NEED = ["Open", "High", "Low", "Close", "Volume"]


TAIL = {"behind": 0, "total": 0, "chart": 0, "stooq": 0, "still": 0, "err": {}, "probe": []}
US_RETRY = int(os.getenv("US_RETRY", "2"))                 # 늦은 종목이 절반 넘으면 미국 재수집 횟수
US_RETRY_WAIT = float(os.getenv("US_RETRY_WAIT_MIN", "20")) # 재수집 전 대기(분)
TAIL_PROBE_N = int(os.getenv("TAIL_PROBE_N", "4"))          # 보강 경로 진단: 이 수만큼 마지막 봉을 지우고 되살리는지 시험


def _tail_reset():
    TAIL.update(behind=0, total=0, chart=0, stooq=0, still=0, err={}, probe=[])
    _TRY.update(chart=0, stooq=0)
    _OFF.clear()


def _probe(msg):
    with _TAIL_LOCK:
        if len(TAIL["probe"]) < 12:
            TAIL["probe"].append(msg)
    print("  [tail] " + msg, flush=True)
_TAIL_LOCK = threading.Lock()
TAIL_TIMEOUT = 5                                            # 보강 요청 타임아웃(초)
TAIL_PROBE = 15                                             # 경로별 처음 이만큼 시도해 한 번도 못 채우면 그 경로는 끈다
_TRY = {"chart": 0, "stooq": 0}
_OFF = set()


def _route_ok(name):
    """차단기: 이 경로를 이번 종목에 시도해도 되는가. 되면 시도 횟수를 센다."""
    with _TAIL_LOCK:
        if name in _OFF:
            return False
        _TRY[name] += 1
        return True


def _route_fail(name):
    with _TAIL_LOCK:
        if name not in _OFF and TAIL[name] == 0 and _TRY[name] >= TAIL_PROBE:
            _OFF.add(name)
            print(f"  [us] 보강 경로 '{name}' 차단: 처음 {_TRY[name]}번 시도에서 한 번도 못 채움", flush=True)


def _tinc(k):
    with _TAIL_LOCK:
        TAIL[k] += 1


def _terr(k, e):
    key = f"{k}:{type(e).__name__}"                         # 오류 종류별로 센다
    with _TAIL_LOCK:
        TAIL["err"][key] = TAIL["err"].get(key, 0) + 1


def tail_diag():
    """미국 마지막봉 보강 결과 한 줄 — universe_us.json 의 diag 에 남긴다."""
    err = ",".join(f"{k}={v}" for k, v in sorted(TAIL["err"].items(), key=lambda x: -x[1])) or "없음"
    off = ",".join(sorted(_OFF)) or "없음"
    return (f"마지막봉보강(기준일={_us_expected()}): 늦음={TAIL['behind']} "
            f"차트={TAIL['chart']}/{_TRY['chart']}시도 스투크={TAIL['stooq']}/{_TRY['stooq']}시도 "
            f"미해결={TAIL['still']} 차단된경로[{off}] 오류[{err}]"
            + (" 응답[" + " | ".join(TAIL["probe"][:4]) + "]" if TAIL["probe"] else ""))


def _upto(d, day):
    if d is None:
        return None
    d = d[pd.to_datetime(d.index).date <= day]
    return d if not d.empty else None


def _last(d):
    return pd.Timestamp(d.index[-1]).date()


def _kr_intraday():
    """국내 장이 아직 끝나지 않았는가(평일 15:40 KST 전). 이때 받은 당일 봉은 확정 종가가 아니다."""
    now = datetime.now(KST)
    return now.weekday() < 5 and (now.hour, now.minute) < (15, 40)


def _is_kr(code):
    return bool(re.fullmatch(r"\d[0-9A-Z]{5}", code))


def fetch_ohlcv(code, tries=3):
    d = _fetch_ohlcv(code, tries)
    if d is None and ("." in code or "/" in code):          # BRK.B → BRK-B (야후 표기)
        d = _fetch_ohlcv(code.replace(".", "-").replace("/", "-"), tries)
    if d is None:
        return d
    if _is_kr(code):
        # 장중에 돌면 당일 봉은 현재가 — 직전 거래일 종가까지만 쓴다
        if _kr_intraday() and _last(d) >= datetime.now(KST).date():
            d = d[pd.to_datetime(d.index).date < datetime.now(KST).date()]
        return d if not d.empty else None
    exp = _us_expected()                                    # 미국: 마지막 거래일 봉이 빠졌으면 다른 소스로 채운다
    _tinc("total")
    d = _upto(d, exp)                                       # 장중에 돌면 당일 봉은 현재가 — 마지막 확정 거래일까지만
    if d is None or _last(d) >= exp:
        return d
    _tinc("behind")
    for name, fn in (("chart", _yahoo_tail), ("stooq", _stooq_tail)):   # FDR 의 YAHOO: 경로는 날짜가 하루 밀려 들어와 쓰지 않는다
        if not _route_ok(name):
            continue
        try:
            d2 = _upto(fn(code, d), exp)
            if d2 is not None and _last(d2) > _last(d):
                d = d2
                _tinc(name)
                if _last(d) >= exp:
                    return d
                continue
        except Exception as e:
            _terr(name, e)
        _route_fail(name)
    _tinc("still")
    return d


def _merge_tail(d, t):
    t = t.dropna(subset=["Close"])
    t.index = pd.to_datetime(t.index).tz_localize(None).normalize()
    base = d.copy(); base.index = pd.to_datetime(base.index).tz_localize(None).normalize()
    new = t[t.index > base.index[-1]][NEED]
    return pd.concat([base, new]) if not new.empty else d


def _stooq_tail(code, d):
    import io, requests
    sym = code.replace("/", "-").replace(".", "-").lower() + ".us"
    r = requests.get("https://stooq.com/q/d/l/", params={"s": sym, "i": "d"},
                     timeout=TAIL_TIMEOUT, headers={"User-Agent": "Mozilla/5.0"})
    if TAIL["stooq"] == 0 and _TRY["stooq"] <= 3:
        _probe(f"stooq {code} http={r.status_code} body={r.text[:90]!r}")
    t = pd.read_csv(io.StringIO(r.text))
    if "Date" not in t.columns:
        raise ValueError("CSV 아님: " + r.text[:40].replace("\n", " "))
    t = t.rename(columns={c: str(c).capitalize() for c in t.columns}).set_index("Date").tail(15)
    return _merge_tail(d, t)


def _yahoo_tail(code, d):
    sym = code.replace(".", "-").replace("/", "-")
    import requests
    r = None
    for host in ("query1", "query2"):
        r = requests.get(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}",
                         params={"range": "10d", "interval": "1d"}, timeout=TAIL_TIMEOUT,
                         headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code == 200:
            break
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    meta = res.get("meta", {})
    off = int(meta.get("gmtoffset") or -14400)                           # 거래소 현지 날짜로
    idx = (pd.to_datetime(res.get("timestamp") or [], unit="s") + pd.Timedelta(seconds=off)).normalize()
    t = pd.DataFrame({"Open": q.get("open"), "High": q.get("high"), "Low": q.get("low"),
                      "Close": q.get("close"), "Volume": q.get("volume")}, index=idx)
    # 장 마감 직후엔 당일 봉의 종가가 비어 있고 meta 에만 확정가가 있는 경우가 있다 → meta 로 채운다
    rmt, rmp = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
    fixed = ""
    if rmt and rmp:
        lt = pd.to_datetime(rmt, unit="s") + pd.Timedelta(seconds=off)
        day = lt.normalize()
        if (lt.hour, lt.minute) >= (16, 0):                              # 정규장 마감 후 시각의 가격만
            bar = dict(Open=rmp, High=meta.get("regularMarketDayHigh") or rmp, Low=meta.get("regularMarketDayLow") or rmp,
                       Close=rmp, Volume=meta.get("regularMarketVolume") or 0)
            if day in t.index:
                row = t.loc[day] if not isinstance(t.loc[day], pd.DataFrame) else t.loc[day].iloc[-1]
                if pd.isna(row["Close"]):
                    for k, v in bar.items():
                        if k == "Close" or pd.isna(row[k]):
                            t.loc[day, k] = v
                    fixed = "meta로 당일 종가 채움"
            else:
                t.loc[day] = bar
                fixed = "meta로 당일 봉 추가"
    if TAIL["chart"] == 0 and _TRY["chart"] <= 4:
        tail3 = [(str(i.date())[5:], None if pd.isna(c) else round(float(c), 2)) for i, c in zip(t.index[-3:], t["Close"].iloc[-3:])]
        mt = (pd.to_datetime(rmt, unit="s") + pd.Timedelta(seconds=off)).strftime("%m-%d %H:%M") if rmt else None
        _probe(f"chart {code} http={r.status_code} bars={len(t)} last3={tail3} meta={mt}/{rmp} base={_last(d)} {fixed}")
    return _merge_tail(d, t)


def _fetch_ohlcv(code, tries=3):
    for a in range(tries):
        try:
            d = fdr.DataReader(code, START, END)
            if d is None or d.empty:
                return None
            d = d.rename(columns={c: str(c).capitalize() for c in d.columns})
            if not all(c in d.columns for c in NEED):
                return None
            d = d[NEED].sort_index().dropna(subset=["Close"])   # 소스가 마지막 날 빈 봉(NaN)을 주는 경우가 있다
            return d if not d.empty else None
        except Exception:
            if a == tries - 1:
                return None
            time.sleep(0.8 * (a + 1))
    return None


def _col(df, *names):
    for nm in names:
        if nm in df.columns:
            return df[nm]
    return None


DIAG = {}
_SERIES = None


def _sector_from_file():
    """리포에 커밋해 둔 업종 매핑(output/sector_map_kr.json)을 읽는다.

    KRX·네이버는 깃허브 액션 러너 IP 를 막기 때문에 액션 안에서는 업종을
    받을 수 없다. make_sector_map.py 를 내 PC 에서 한 번 돌려 만든 이 파일이
    있으면 외부 접속 없이 업종이 채워진다."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "output", "sector_map_kr.json")
    if not os.path.exists(path):
        return {}, "(파일 없음)"
    try:
        with open(path, encoding="utf-8") as f:
            js = json.load(f)
    except Exception as e:
        return {}, f"(읽기 실패 {type(e).__name__}:{str(e)[:40]})"
    raw = js.get("map") or {}
    m = {}
    for k, v in raw.items():
        code, nm = str(k).zfill(6), _safe_str(v)
        if code and nm:
            m[code] = nm
    return m, f"(생성 {js.get('generated_at', '?')[:10]}, 출처 {js.get('source', '?')})"


def kr_sector_map(tickers):
    """국내 업종(섹터) 매핑. 여러 경로를 순서대로 시도하고 진단 로그를 함께 돌려준다."""
    diag, best, best_hit = [], {}, 0

    # (0) 리포에 커밋된 업종 매핑 — 액션에서 외부 접속이 막혀도 이건 항상 읽힌다
    fm, fnote = _sector_from_file()
    if fm:
        hit = sum(1 for t in tickers if t in fm)
        diag.append(f"FILE={hit}/{len(tickers)}{fnote}")
        best, best_hit = fm, hit
        if best_hit >= len(tickers) * 0.6:
            return best, diag
    else:
        diag.append(f"FILE=0{fnote}")

    # (1) FinanceDataReader 상세 리스팅들
    for src in ("KRX-DESC", "KRX", "KOSPI", "KOSDAQ"):
        try:
            df = fdr.StockListing(src)
        except Exception as e:
            diag.append(f"{src}=예외:{type(e).__name__}")
            continue
        if df is None or not len(df):
            diag.append(f"{src}=빈결과")
            continue
        c = _col(df, "Code", "Symbol", "종목코드")
        sec = _col(df, "Sector", "Industry", "업종", "업종명", "SectorName", "IndustryName")
        if c is None or sec is None:
            diag.append(f"{src}=업종컬럼없음({','.join(map(str, list(df.columns)[:12]))})")
            continue
        m = {}
        for k, v in zip(c.astype(str).str.zfill(6), sec.astype(str)):
            v = v.strip()
            if v and v.lower() not in ("nan", "none", "-"):
                m[k] = v
        hit = sum(1 for t in tickers if t in m)
        diag.append(f"{src}={hit}/{len(tickers)}")
        if hit > best_hit:
            best, best_hit = m, hit
        if best_hit >= len(tickers) * 0.8:
            return best, diag

    # (2) 네이버 금융 업종 분류 — 가장 안정적인 경로
    try:
        m = _sector_from_naver()
        hit = sum(1 for t in tickers if t in m)
        diag.append(f"NAVER={hit}/{len(tickers)}")
        if hit > best_hit:
            best, best_hit = m, hit
        if best_hit >= len(tickers) * 0.6:
            return best, diag
    except Exception as e:
        diag.append(f"NAVER=예외:{type(e).__name__}:{str(e)[:60]}")

    # (3) pykrx — KRX 업종지수의 구성종목으로 업종을 역산
    try:
        m = _sector_from_pykrx()
        hit = sum(1 for t in tickers if t in m)
        diag.append(f"PYKRX={hit}/{len(tickers)}")
        if hit > best_hit:
            best, best_hit = m, hit
        if best_hit >= len(tickers) * 0.6:
            return best, diag
    except Exception as e:
        diag.append(f"PYKRX=예외:{type(e).__name__}:{str(e)[:60]}")

    # (4) KRX 업종분류 현황 API
    try:
        m, note = _sector_from_krx()
        hit = sum(1 for t in tickers if t in m)
        diag.append(f"KRX-API={hit}/{len(tickers)}{note}")
        if hit > best_hit:
            best, best_hit = m, hit
    except Exception as e:
        diag.append(f"KRX-API=예외:{type(e).__name__}:{str(e)[:60]}")

    return best, diag


def _sector_from_naver():
    """네이버 금융 업종별 시세에서 종목코드 → 업종명 매핑을 만든다."""
    import re
    import requests
    H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    BASE = "https://finance.naver.com"
    def _get(u):
        """네이버가 EUC-KR 에서 UTF-8 로 바뀌어도 읽히도록 인코딩을 자동 판별한다."""
        b = requests.get(u, headers=H, timeout=30).content
        for enc in ("euc-kr", "cp949", "utf-8"):
            try:
                return b.decode(enc)
            except UnicodeDecodeError:
                continue
        return b.decode("utf-8", "ignore")

    html = _get(BASE + "/sise/sise_group.naver?type=upjong")
    links = re.findall(r'href="([^"]*sise_group_detail[^"]*)"[^>]*>(.*?)</a>', html, re.S)
    if not links:   # 페이지 개편 대비 — 링크 태그 모양이 달라져도 no= 와 라벨만 건진다
        links = [(f"no={no}", lab) for no, lab in
                 re.findall(r'type=upjong&(?:amp;)?no=(\d+)[^>]*>\s*([^<]{1,40})', html)]
    groups = []
    seen = set()
    for href, label in links:
        mo = re.search(r'no=(\d+)', href)
        nm = re.sub(r"<[^>]+>", "", label).replace("&amp;", "&").strip()
        if mo and nm and mo.group(1) not in seen:
            seen.add(mo.group(1))
            groups.append((mo.group(1), nm))
    if not groups:
        i = html.find("upjong")
        snip = html[max(0, i - 140):i + 200] if i >= 0 else html[:220]
        raise RuntimeError(f"업종 목록 파싱 실패(len={len(html)}) 조각={snip!r}"[:420])
    m = {}
    for no, nm in groups:
        dh = _get(f"{BASE}/sise/sise_group_detail.naver?type=upjong&no={no}")
        for code in re.findall(r'code=(\d{6})', dh):
            m.setdefault(code, nm)
        time.sleep(0.12)
    return m


def _sector_from_pykrx():
    """pykrx 로 KRX 업종지수별 구성종목을 받아 종목 → 업종 매핑을 만든다."""
    try:
        from pykrx import stock
    except ImportError:
        import subprocess
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pykrx"],
                       check=True, timeout=300)
        from pykrx import stock

    day = None
    for back in range(0, 15):
        d = (datetime.now(KST) - timedelta(days=back)).strftime("%Y%m%d")
        try:
            if len(stock.get_index_ticker_list(date=d, market="KOSPI")):
                day = d
                break
        except Exception:
            continue
    if day is None:
        raise RuntimeError("영업일을 찾지 못함")

    # 업종이 아닌 규모별·전체 지수는 제외
    SKIP = ("코스피", "코스닥", "대형주", "중형주", "소형주", "지수", "우선주",
            "KRX", "K-뉴딜", "배당", "가치", "ESG", "섹터", "글로벌")
    m = {}
    for market in ("KOSPI", "KOSDAQ"):
        for idx in stock.get_index_ticker_list(date=day, market=market):
            try:
                nm = stock.get_index_ticker_name(idx).strip()
            except Exception:
                continue
            if any(k in nm for k in SKIP):
                continue
            try:
                codes = stock.get_index_portfolio_deposit_file(idx, date=day)
            except Exception:
                continue
            for c in codes or []:
                m.setdefault(str(c).zfill(6), nm)
            time.sleep(0.05)
    if not m:
        raise RuntimeError("업종지수 구성종목이 비어 있음")
    return m


# ── KRX 데이터포털 공통 세션 ────────────────────────────────
# data.krx.co.kr 은 쿠키 없이 getJsonData.cmd 로 POST 하면 본문에 'LOGOUT' 을
# 돌려준다(HTTP 400). 로더 페이지를 먼저 GET 해서 세션 쿠키를 받아두고,
# 그 세션으로만 POST 한다. 쿠키가 만료되면 한 번 재발급 후 재시도한다.
_KRX_SESS = None
_KRX_URL = "https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd"
_KRX_REF = "https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd"


def _krx_session(fresh=False):
    global _KRX_SESS
    if _KRX_SESS is not None and not fresh:
        return _KRX_SESS
    import requests
    s = requests.Session()
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/125.0 Safari/537.36",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
        "Referer": _KRX_REF,
        "Origin": "https://data.krx.co.kr",
        "X-Requested-With": "XMLHttpRequest",
    })
    for u in (_KRX_REF + "?menuId=MDC0201", "https://data.krx.co.kr/"):
        try:
            s.get(u, timeout=20)
        except Exception:
            pass
    _KRX_SESS = s
    return s


def _krx_post(bld, **data):
    """KRX getJsonData 호출. 쿠키 문제면 세션을 새로 받아 한 번 더 시도한다."""
    global _KRX_SESS
    payload = {"bld": bld, "locale": "ko_KR", "csvxls_isNo": "false", "money": "1"}
    payload.update(data)
    last = ""
    for attempt in (0, 1):
        s = _krx_session(fresh=(attempt == 1))
        try:
            r = s.post(_KRX_URL, data=payload, timeout=30)
        except Exception as e:
            last = f"{type(e).__name__}:{str(e)[:50]}"
            continue
        txt = (r.text or "").strip()
        if txt.startswith("{") or txt.startswith("["):
            try:
                return r.json()
            except Exception as e:
                last = f"JSON파싱:{str(e)[:40]}"
                continue
        last = f"비JSON {r.status_code}: {txt[:60]!r}"
        _KRX_SESS = None          # 쿠키 재발급 유도
    raise RuntimeError(last or "KRX 응답 없음")


def _krx_rows(js):
    return js.get("block1") or js.get("OutBlock_1") or js.get("output") or []


def _krx_num(v):
    """'1,234,567' → 1234567.0, 빈값/'-' → nan"""
    t = str(v or "").replace(",", "").strip()
    if not t or t in ("-", "N/A"):
        return float("nan")
    try:
        return float(t)
    except Exception:
        return float("nan")


def _krx_business_days(n=10):
    for back in range(n):
        yield (datetime.now(KST) - timedelta(days=back)).strftime("%Y%m%d")


def krx_market_data():
    """전종목 시세(MDCSTAT01501)로 시가총액·거래대금·시장구분을 받는다.
    FinanceDataReader 의 KRX 리스팅에서 Marcap/Amount 컬럼이 사라졌을 때의 대체 경로."""
    note = ""
    for day in _krx_business_days(10):
        out = {}
        for mkt in ("STK", "KSQ"):
            try:
                js = _krx_post("dbms/MDC/STAT/standard/MDCSTAT01501",
                               mktId=mkt, trdDd=day, share="1")
            except Exception as e:
                note = f"({mkt} {type(e).__name__}:{str(e)[:50]})"
                return {}, note
            for row in _krx_rows(js):
                code = str(row.get("ISU_SRT_CD") or "").zfill(6)
                if not code or code in out:   # 시장 간 중복 시 먼저 받은 쪽을 남긴다
                    continue
                out[code] = {
                    "mcap": _krx_num(row.get("MKTCAP")) / 1e8,        # 억원
                    "value": _krx_num(row.get("ACC_TRDVAL")) / 1e8,   # 억원
                    "seg": "KOSPI" if mkt == "STK" else "KOSDAQ",
                }
        if out:
            return out, f"(기준일 {day}, {len(out)}종목)"
    return {}, note or "(모든 날짜 빈결과)"


# PER/PBR/배당수익률 화면은 시세 화면과 menuId 가 달라, 세션을 그 화면으로
# 맞춰 주지 않으면 KRX 가 400 'LOGOUT' 을 돌려준다.
_KRX_FUND_VARIANTS = [
    ("MDC0201020506", {"searchType": "1", "share": "1"}),
    ("MDC0201020506", {"share": "1"}),
    ("MDC0201020506", {"searchType": "1", "share": "1", "strtDd": "", "endDd": "",
                       "isuCd": "", "isuCd2": ""}),
    ("MDC0201", {"searchType": "1", "share": "1"}),
]


def _krx_prime(menu_id):
    """해당 통계 화면을 한 번 열어 세션 쿠키를 그 화면에 맞춘다."""
    s = _krx_session()
    for u in (f"{_KRX_REF}?menuId={menu_id}", _KRX_REF):
        try:
            s.get(u, timeout=20)
        except Exception:
            pass
    return s


def krx_fundamental(day=None, _variant=None):
    """전종목 PER/EPS/PBR/BPS/DPS/배당수익률 (MDCSTAT03501)."""
    global _KRX_SESS
    days = [day] if day else list(_krx_business_days(10))
    variants = [_variant] if _variant else _KRX_FUND_VARIANTS
    notes = []
    for menu_id, extra in variants:
        _KRX_SESS = None                 # 화면별로 세션을 새로 잡는다
        _krx_prime(menu_id)
        for d in days:
            out, err = {}, ""
            for mkt in ("STK", "KSQ"):
                try:
                    js = _krx_post("dbms/MDC/STAT/standard/MDCSTAT03501",
                                   mktId=mkt, trdDd=d, **extra)
                except Exception as e:
                    err = f"{type(e).__name__}:{str(e)[:44]}"
                    break
                for row in _krx_rows(js):
                    code = str(row.get("ISU_SRT_CD") or "").zfill(6)
                    if not code or code in out:
                        continue
                    out[code] = {
                        "eps": _krx_num(row.get("EPS")),
                        "per": _krx_num(row.get("PER")),
                        "bps": _krx_num(row.get("BPS")),
                        "pbr": _krx_num(row.get("PBR")),
                        "dps": _krx_num(row.get("DPS")),
                        "dvd": _krx_num(row.get("DVD_YLD")),
                    }
            if out:
                return out, f"(기준일 {d}, menu {menu_id}, {len(out)}종목)"
            if err:
                notes.append(f"{menu_id}:{err}")
                break                     # 같은 변형으로 날짜만 바꿔도 소용없다
        else:
            notes.append(f"{menu_id}:모든날짜빈결과")
    return {}, "(" + " / ".join(notes[:4]) + ")"


def load_fundamental_file():
    """로컬에서 뽑아 커밋해 둔 실적(output/consensus_kr.json)의 EPS·BPS.
    EPS·BPS 는 분기에 한 번만 바뀌므로, 주가만 매일 나눠 주면 PER·PBR 이 최신이 된다."""
    m, note = load_consensus_kr()
    if not m:
        return {}, note
    out = {}
    for code, v in m.items():
        eps, bps = v.get("eps"), v.get("bps")
        if eps is None and bps is None:
            continue
        out[code] = {"eps": eps, "bps": bps, "dps": v.get("dps"),
                     "per": None, "pbr": None, "dvd": v.get("dvd")}
    return out, note


def krx_per_history(months=12):
    """월 1회 스냅샷으로 최근 1년치 PER 을 모아 밴드 위치를 계산할 재료를 만든다.
    EPS 가 분기마다 바뀌므로, 주가 밴드와 달리 PER 밴드는 독립적인 정보를 준다."""
    hist, taken = {}, []
    now = datetime.now(KST)
    for k in range(1, months + 1):
        target = now - timedelta(days=30 * k)
        got = None
        for back in range(0, 6):          # 휴장이면 직전 영업일로
            d = (target - timedelta(days=back)).strftime("%Y%m%d")
            try:
                snap, _ = krx_fundamental(d)
            except Exception:
                snap = {}
            if snap:
                got = (d, snap)
                break
        if not got:
            continue
        d, snap = got
        taken.append(d)
        for code, v in snap.items():
            per = v.get("per")
            if per and np.isfinite(per) and per > 0:
                hist.setdefault(code, []).append(per)
        time.sleep(0.2)
    return hist, f"({len(taken)}개월치: {','.join(taken[:3])}…)" if taken else "(수집 실패)"


def _sector_from_krx():
    """KRX 업종분류 현황(MDCSTAT03901). 휴장이면 직전 영업일까지 되짚는다."""
    note, m = "", {}
    for day in _krx_business_days(6):
        m = {}
        for mkt in ("STK", "KSQ"):
            try:
                js = _krx_post("dbms/MDC/STAT/standard/MDCSTAT03901",
                               mktId=mkt, trdDd=day)
            except Exception as e:
                return {}, f"({mkt} {type(e).__name__}:{str(e)[:60]})"
            for row in _krx_rows(js):
                code = str(row.get("ISU_SRT_CD") or row.get("ISU_CD") or "").zfill(6)
                nm = str(row.get("IDX_IND_NM") or row.get("SECT_TP_NM") or "").strip()
                if code and nm:
                    m[code] = nm
        if m:
            return m, f"(기준일 {day})"
    return m, note or "(모든 날짜 빈결과)"


def universe_kr():
    listing = fdr.StockListing("KRX")
    df = listing.copy()
    code = _col(df, "Code", "Symbol", "종목코드")
    name = _col(df, "Name", "종목명")
    if code is None:
        raise RuntimeError(f"종목코드 컬럼 없음: {list(df.columns)}")
    u = pd.DataFrame({
        "ticker": code.astype(str).str.zfill(6),
        "name": (name if name is not None else code).astype(str),
    })
    mc = _col(df, "Marcap", "MarketCap", "시가총액")
    u["mcap"] = pd.to_numeric(mc, errors="coerce") / 1e8 if mc is not None else np.nan
    amt = _col(df, "Amount", "거래대금")
    if amt is not None:
        u["value"] = pd.to_numeric(amt, errors="coerce") / 1e8
    else:
        c, v = _col(df, "Close", "종가"), _col(df, "Volume", "거래량")
        u["value"] = (pd.to_numeric(c, errors="coerce") * pd.to_numeric(v, errors="coerce") / 1e8
                      if c is not None and v is not None else np.nan)
    mk = _col(df, "Market", "시장구분")
    u["market_seg"] = mk.astype(str) if mk is not None else ""

    # FDR 의 KRX 리스팅에서 Marcap/Amount 컬럼이 사라지면 시총 필터가 통째로
    # 무력화돼 유니버스가 KONEX 까지 부풀고 mcap 이 스키마에서 빠진다.
    # 그때는 KRX 전종목 시세로 메운다.
    need_cap = not u["mcap"].notna().any()
    need_val = not u["value"].notna().any()
    if need_cap or need_val:
        try:
            md, mnote = krx_market_data()
        except Exception as e:
            md, mnote = {}, f"(예외 {type(e).__name__}:{str(e)[:50]})"
        DIAG["kr_market"] = [f"KRX-시세={len(md)}종목{mnote}"]
        print("시총/거래대금 보완: " + DIAG["kr_market"][0])
        if md:
            if need_cap:
                u["mcap"] = u["ticker"].map(lambda t: md.get(t, {}).get("mcap", np.nan))
            if need_val:
                u["value"] = u["ticker"].map(lambda t: md.get(t, {}).get("value", np.nan))
            blank_seg = u["market_seg"].isin(["", "nan", "None"])
            u.loc[blank_seg, "market_seg"] = u.loc[blank_seg, "ticker"].map(
                lambda t: md.get(t, {}).get("seg", ""))

    # 리스팅에 시총이 있으면 참조 파일로 남기고, 없으면(장중·KRX 차단) 참조 파일의 시총으로 거른다.
    # 시총 필터가 통째로 빠지면 유니버스가 두 배로 부풀어 실행마다 종목 수가 크게 달라진다.
    px = _col(df, "Close", "종가")
    u["ref_px"] = np.nan
    if u["mcap"].notna().mean() >= 0.5:
        try:
            ref = {t: [round(float(m), 1), float(c) if pd.notna(c) else None]
                   for t, m, c in zip(u["ticker"], u["mcap"],
                                      pd.to_numeric(px, errors="coerce") if px is not None else [np.nan] * len(u))
                   if pd.notna(m) and m > 0}
            with open(MCAP_REF, "w", encoding="utf-8") as f:
                json.dump({"at": datetime.now(KST).strftime("%Y-%m-%d %H:%M"), "m": ref}, f, separators=(",", ":"))
        except Exception as e:
            print(f"시총 참조 파일 저장 실패: {e}", file=sys.stderr)
    else:
        try:
            ref = json.load(open(MCAP_REF, encoding="utf-8"))
            u["mcap"] = u["ticker"].map(lambda t: (ref["m"].get(t) or [np.nan])[0])
            u["ref_px"] = u["ticker"].map(lambda t: (ref["m"].get(t) or [None, None])[1])
            DIAG["kr_market"] = DIAG.get("kr_market", []) + [f"시총=참조파일({ref.get('at')}, {int(u['mcap'].notna().sum())}종목)"]
        except Exception as e:
            DIAG["kr_market"] = DIAG.get("kr_market", []) + [f"시총=없음(참조파일 {type(e).__name__})"]
        print("시총 보완: " + DIAG["kr_market"][-1])

    # KONEX 는 거래가 거의 없어 지표가 의미를 갖지 못한다 — 유니버스에서 제외
    u = u[~u["market_seg"].str.upper().str.contains("KONEX|코넥스", na=False)]

    smap, diag = kr_sector_map(set(u["ticker"]))
    DIAG["kr_sector"] = diag
    u["sector"] = u["ticker"].map(smap).map(_safe_str) if smap else ""
    blank = u["sector"].isin(["", "nan", "None"])
    u.loc[blank, "sector"] = u.loc[blank, "market_seg"]
    print("업종 매핑 진단: " + " | ".join(diag))

    u = u[~u["name"].str.contains("스팩", na=False)]
    u = u[~u["name"].str.contains(r"우[A-Z]?$|\d우", regex=True, na=False)]
    u = u[u["ticker"].str.endswith("0")]
    global PREV_KR
    prev = previous_universe("kr")
    # 시총이 빠진 채 부풀었던 실행분은 '직전 유니버스'로 치지 않는다
    PREV_KR = set(prev["ticker"]) if prev is not None and prev["mcap"].notna().mean() >= 0.5 else set()
    if u["mcap"].notna().any():
        cap = u["mcap"].fillna(0)
        u = u[(cap >= MIN_CAP_KR) | (u["ticker"].isin(PREV_KR) & (cap >= MIN_CAP_KR * KEEP_CAP))]
    # 거래대금은 하루치가 아니라 20거래일 평균으로 run_market 에서 거른다(하루치는 종목이 매일 들락날락한다)
    try:
        adm = fdr.StockListing("KRX-ADMINISTRATIVE")
        ac = _col(adm, "Code", "Symbol", "종목코드")
        if ac is not None:
            u = u[~u["ticker"].isin(set(ac.astype(str).str.zfill(6)))]
    except Exception as e:
        print(f"관리종목 조회 생략: {e}", file=sys.stderr)

    u = (u.drop_duplicates("ticker")
          .sort_values("value", ascending=False)
          .head(MAX_KR).reset_index(drop=True))
    return u


# 포트폴리오·차트용 ETF — 시총 리스팅에 없어 따로 붙인다(레버리지·인버스·지수·채권·금·달러).
# 추천·숏 후보·시장 건전도·백테스트에서는 빠진다(is_etf / 시계열 e=1).
ETF_US = {
    "SOXL": "Direxion 반도체 3배", "SOXS": "Direxion 반도체 인버스 3배", "TQQQ": "ProShares 나스닥100 3배",
    "SQQQ": "ProShares 나스닥100 인버스 3배", "UPRO": "ProShares S&P500 3배", "SPXU": "ProShares S&P500 인버스 3배",
    "TECL": "Direxion 기술주 3배", "TNA": "Direxion 러셀2000 3배", "LABU": "Direxion 바이오 3배",
    "NVDL": "GraniteShares 엔비디아 2배", "TSLL": "Direxion 테슬라 2배", "CONL": "GraniteShares 코인베이스 2배",
    "KORU": "Direxion 한국 3배", "UVXY": "ProShares VIX 1.5배",
    "SPY": "SPDR S&P500", "VOO": "Vanguard S&P500", "QQQ": "Invesco 나스닥100", "IWM": "iShares 러셀2000",
    "DIA": "SPDR 다우존스", "VTI": "Vanguard 미국 전체", "SMH": "VanEck 반도체", "SOXX": "iShares 반도체",
    "XLK": "SPDR 기술", "XLE": "SPDR 에너지", "XLF": "SPDR 금융", "ARKK": "ARK 혁신", "SCHD": "Schwab 배당",
    "JEPI": "JPMorgan 커버드콜", "EWY": "iShares 한국", "TLT": "iShares 미국채 20년+", "TMF": "Direxion 미국채 20년 3배",
    "IEF": "iShares 미국채 7-10년", "SHY": "iShares 미국채 1-3년", "BIL": "SPDR 미국 단기국채 1-3개월",
    "SGOV": "iShares 미국 단기국채 0-3개월", "GLD": "SPDR 금", "SLV": "iShares 은", "USO": "US 원유",
    "IBIT": "iShares 비트코인", "UUP": "Invesco 달러 강세",
}
ETF_KR = {
    "069500": "KODEX 200", "122630": "KODEX 레버리지", "252670": "KODEX 200선물인버스2X", "114800": "KODEX 인버스",
    "229200": "KODEX 코스닥150", "233740": "KODEX 코스닥150레버리지", "251340": "KODEX 코스닥150선물인버스",
    "360750": "TIGER 미국S&P500", "133690": "TIGER 미국나스닥100", "381170": "TIGER 미국테크TOP10 INDXX",
    "379800": "KODEX 미국S&P500TR", "390390": "KODEX 미국반도체MV", "091160": "KODEX 반도체", "305720": "KODEX 2차전지산업",
    "261240": "KODEX 미국달러선물", "261250": "KODEX 미국달러선물레버리지", "132030": "KODEX 골드선물(H)",
    "153130": "KODEX 단기채권", "357870": "TIGER CD금리투자KIS(합성)", "423160": "KODEX KOFR금리액티브(합성)",
    "148070": "KOSEF 국고채10년", "305080": "TIGER 미국채10년선물", "304660": "KODEX 미국채울트라30년선물(H)",
}


def add_etfs(mk, uni):
    """유니버스에 ETF 를 붙인다(이미 있으면 그대로). ETF_EXTRA 환경변수로 더할 수 있다: 'TICKER:이름,…'"""
    etf = dict(ETF_US if mk == "us" else ETF_KR)
    for x in os.getenv("ETF_EXTRA_" + mk.upper(), "").split(","):
        if ":" in x:
            t, n = x.split(":", 1)
            etf[t.strip().upper() if mk == "us" else t.strip().zfill(6)] = n.strip()
    have = set(uni["ticker"])
    add = pd.DataFrame([{"ticker": t, "name": n, "mcap": np.nan, "value": np.nan, "sector": "ETF"}
                        for t, n in etf.items() if t not in have])
    ETF_SET.update(etf)
    return pd.concat([uni, add], ignore_index=True) if len(add) else uni


ETF_SET = set()


def universe_us():
    frames, notes = [], []
    for src in ("S&P500", "NASDAQ", "NYSE"):
        try:
            f = fdr.StockListing(src)
            if f is not None and len(f):
                frames.append(f)
                notes.append(f"{src}={len(f)}행({','.join(map(str, list(f.columns)[:8]))})")
            else:
                notes.append(f"{src}=빈결과")
        except Exception as e:
            notes.append(f"{src}=예외:{type(e).__name__}:{str(e)[:50]}")
    DIAG["us_listing"] = notes
    print("미국 리스팅: " + " | ".join(notes))
    if not frames:
        raise RuntimeError("미국 종목 리스트를 받지 못했습니다 — " + " | ".join(notes))
    df = pd.concat(frames, ignore_index=True)
    sym = _col(df, "Symbol", "Code")
    nm = _col(df, "Name")
    u = pd.DataFrame({
        # BRK/B · BRK B · BRK-B 같은 클래스 주식 표기를 BRK.B 로 통일(정규식 필터에서 빠지던 문제)
        "ticker": sym.astype(str).str.strip().str.upper().str.replace(r"[/\s\-]+", ".", regex=True),
        "name": (nm if nm is not None else sym).astype(str),
    })
    mc = _col(df, "MarketCap", "Marcap")
    u["mcap"] = pd.to_numeric(mc, errors="coerce") / 1e6 if mc is not None else np.nan
    ind = _col(df, "Sector", "Industry")   # 큰 분류를 우선
    u["sector"] = ind.map(_safe_str) if ind is not None else ""
    smap = {}
    try:                                   # S&P500 밖 종목은 나스닥 API 업종으로 채운다
        smap = us_sector_map()
        blank = u["sector"].isin(["", "nan", "None"])
        u.loc[blank, "sector"] = u.loc[blank, "ticker"].map(lambda t: smap.get(t, ""))
        notes.append(f"나스닥업종={len(smap)}종목·보강 {int(blank.sum() - u['sector'].isin(['', 'nan', 'None']).sum())}건")
    except Exception as e:
        notes.append(f"나스닥업종=예외:{type(e).__name__}:{str(e)[:40]}")
    DIAG["us_sector"] = DIAG.get("us_listing", []) + [
        ("업종컬럼=" + str(ind.name)) if ind is not None else "업종컬럼없음",
        "가용컬럼=" + ",".join(map(str, list(df.columns)[:14])),
    ]
    u["value"] = np.nan
    u = u[u["ticker"].str.fullmatch(r"[A-Z.\-]{1,6}", na=False)]
    # 리스팅에 시총이 없으면(FDR NASDAQ/NYSE) 나스닥 스크리너 시총으로 채운다 — 없으면 head(MAX_US) 가
    # 리스팅 순서(S&P500→NASDAQ→NYSE)대로 잘라 TSM·BRK.B 같은 NYSE 대형주가 빠진다.
    if US_MCAP:
        miss = u["mcap"].isna()
        u.loc[miss, "mcap"] = u.loc[miss, "ticker"].map(US_MCAP)
        notes.append(f"나스닥시총={int(u['mcap'].notna().sum())}/{len(u)}")
        # FDR 리스팅이 늦게 갱신돼 빠지는 대형 신규상장(예: ANT 앤트로픽)은 나스닥 스크리너에서 보탠다
        have = set(u["ticker"])
        add = [(t, US_NAME.get(t) or t, m) for t, m in US_MCAP.items()
               if m >= US_ADD_MCAP and t not in have and re.fullmatch(r"[A-Z.]{1,6}", t)]
        if add:
            u = pd.concat([u, pd.DataFrame([{"ticker": t, "name": n, "mcap": m, "sector": smap.get(t, ""),
                                             "value": np.nan} for t, n, m in add])], ignore_index=True)
            notes.append("나스닥에서 보탬=" + ",".join(t for t, _, _ in add[:20]))
    if u["mcap"].notna().any():
        u = u[u["mcap"].fillna(0) >= MIN_CAP_US]
        u = u.sort_values("mcap", ascending=False)
    return u.drop_duplicates("ticker").head(MAX_US).reset_index(drop=True)


def _us_div_yield(q):
    """배당수익률(%) — Yahoo 의 dividendYield 는 응답에 따라 % 로도, 비율로도 온다
    (0.42 가 0.42% 인지 42% 인지 구분 불가). 그래서 배당금 ÷ 주가로 직접 계산하고,
    배당금이 없을 때만 비율로 확정된 trailingAnnualDividendYield 를 쓴다."""
    def f(k):
        try:
            v = float(q.get(k))
            return v if np.isfinite(v) else None
        except (TypeError, ValueError):
            return None
    px = f("regularMarketPrice")
    for k in ("dividendRate", "trailingAnnualDividendRate"):
        rate = f(k)
        if rate is not None and px and px > 0:
            y = rate / px * 100
            return y if 0 <= y <= 25 else None
    t = f("trailingAnnualDividendYield")          # 항상 비율(0.0197 = 1.97%)
    if t is not None:
        y = t * 100
        return y if 0 <= y <= 25 else None
    return None


NASDAQ_SECTOR = {"Technology": "Information Technology", "Finance": "Financials",
                 "Basic Materials": "Materials", "Telecommunications": "Communication Services"}


def us_sector_map():
    """나스닥 스크리너 API 로 미국 전 종목 업종을 한 번에 받는다.
    FinanceDataReader 의 NASDAQ·NYSE 리스팅에는 Sector 가 없어 S&P500 밖 종목이 '미분류' 로 남던 문제 보완.
    업종명은 S&P500(GICS) 표기에 맞춘다."""
    import requests
    r = requests.get("https://api.nasdaq.com/api/screener/stocks",
                     params={"tableonly": "true", "limit": "25000", "download": "true"},
                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                            "(KHTML, like Gecko) Chrome/125.0 Safari/537.36",
                              "Accept": "application/json, text/plain, */*",
                              "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"},
                     timeout=40)
    rows = ((r.json() or {}).get("data") or {}).get("rows") or []
    m = {}
    for x in rows:
        sym = _safe_str(x.get("symbol")).upper()
        if not sym:
            continue
        keys = {sym, sym.replace("/", "."), sym.replace("/", "-"), sym.replace("^", "-")}
        try:                                             # 시총(달러) — 유니버스 순위용
            mc = float(str(x.get("marketCap") or "").replace(",", "").replace("$", "") or "nan")
        except ValueError:
            mc = float("nan")
        if np.isfinite(mc) and mc > 0:
            for k in keys:
                US_MCAP.setdefault(k, mc / 1e6)
                US_NAME.setdefault(k, _safe_str(x.get("name")))
        sec = _safe_str(x.get("sector"))
        if not sec:
            continue
        sec = NASDAQ_SECTOR.get(sec, sec)
        for k in keys:
            m.setdefault(k, sec)
    return m


US_MCAP = {}   # us_sector_map 이 채운다: 티커 → 시총(백만달러)
US_NAME = {}   # 같은 곳에서: 티커 → 회사명
US_ADD_MCAP = float(os.getenv("US_ADD_MCAP_MUSD", "20000"))  # 리스팅에 없어도 넣는 대형 신규상장 기준(백만달러)


def yahoo_fundamentals(symbols, est=None, asof=None):
    """Yahoo quote 배치 조회로 미국 종목의 PER·PBR·배당수익률·BPS 를 받는다.
    est 에 dict 를 주면 같은 쿠키·crumb 으로 quoteSummary earningsTrend(올해·내년 추정 EPS)도 받아 채운다."""
    import requests
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"})
    crumb = ""
    try:
        s.get("https://fc.yahoo.com", timeout=15)
        r = s.get("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=15)
        crumb = (r.text or "").strip()
    except Exception as e:
        return {}, [f"crumb 실패:{type(e).__name__}"]
    if not crumb or len(crumb) > 40:
        return {}, [f"crumb 이상:{crumb[:30]!r}"]

    FIELDS = ("trailingPE,forwardPE,priceToBook,epsTrailingTwelveMonths,epsForward,"
              "bookValue,trailingAnnualDividendYield,dividendYield,marketCap,"
              "dividendRate,trailingAnnualDividendRate,regularMarketPrice")
    out, notes, bad = {}, [], 0
    syms = [str(x).replace(".", "-") for x in symbols]       # 야후 표기: BRK.B → BRK-B
    for i in range(0, len(syms), 50):
        chunk = syms[i:i + 50]
        try:
            r = s.get("https://query1.finance.yahoo.com/v7/finance/quote", timeout=30,
                      params={"symbols": ",".join(chunk), "crumb": crumb, "fields": FIELDS})
            js = r.json()
        except Exception as e:
            bad += 1
            if bad <= 2:
                notes.append(f"배치{i//50}:{type(e).__name__}")
            continue
        for q in (js.get("quoteResponse", {}).get("result") or []):
            sym = q.get("symbol")
            if not sym:
                continue
            sym = sym.replace("-", ".")                          # 화면 티커(BRK.B)로 되돌림
            dy = _us_div_yield(q)
            out[sym] = {
                "per": q.get("trailingPE"),
                "fwd_per": q.get("forwardPE"),
                "pbr": q.get("priceToBook"),
                "eps": q.get("epsTrailingTwelveMonths"),
                "fwd_eps": q.get("epsForward"),
                "bps": q.get("bookValue"),
                "dvd": dy,
                "mcap": (q.get("marketCap") / 1e6) if q.get("marketCap") else None,
            }
        time.sleep(0.25)
    notes.insert(0, f"{len(out)}/{len(syms)}종목")
    if est is not None:
        est.update(yahoo_trend(s, crumb, list(symbols), asof))
    return out, notes


# ══════════════════════════════════════════════════════════════
# NTM(지금부터 12개월) 선행 EPS — 회계연도 추정치 FY1·FY2 를 남은 개월 수로 가중
# ══════════════════════════════════════════════════════════════
EST_TIMEOUT = 5                                         # 추정치 요청 타임아웃(초)
EST_PROBE = 15                                          # 처음 이만큼 시도해 한 번도 못 받으면 그 출처는 끈다
_EST_LOCK = threading.Lock()
_EST_CACHE = {}                                         # 시장별 추정치 — 미국 재수집 때 다시 받지 않는다
EST_STAT = {}                                           # 시장별 출처 성공 수·오류 종류


def _month_end(ym):
    y, m = int(ym[:4]), int(ym[5:7])
    nxt = datetime(y + (m == 12), m % 12 + 1, 1)
    return (nxt - timedelta(days=1)).date()


def ntm_eps(fy1, fy2, fy_end, asof):
    """NTM EPS = FY1 × m/12 + FY2 × (12−m)/12.
    m = 기준일(asof)부터 FY1 결산월 말까지 남은 개월 수(일수 ÷ 30.44 반올림, 0~12).
    FY2 가 없으면 FY1 만으로 — partial=True. 반환 (ntm, m, partial)."""
    if fy1 is None:
        return None, None, False
    if isinstance(asof, str):
        asof = datetime.strptime(asof[:10], "%Y-%m-%d").date()
    m = None
    if fy_end:
        m = int(round((_month_end(fy_end) - asof).days / (365.25 / 12)))
        m = max(0, min(12, m))
    if fy2 is None or m is None:
        return fy1, m, True
    return fy1 * m / 12 + fy2 * (12 - m) / 12, m, False


def _est_note(mk, src, e):
    key = f"{src}:{type(e).__name__}" if isinstance(e, Exception) else f"{src}:{e}"
    with _EST_LOCK:
        err = EST_STAT.setdefault(mk, {}).setdefault("err", {})
        err[key] = err.get(key, 0) + 1


def _est_inc(mk, k):
    with _EST_LOCK:
        st = EST_STAT.setdefault(mk, {})
        st[k] = st.get(k, 0) + 1


def _yv(x):
    """야후 숫자 필드 — {raw, fmt} 또는 숫자."""
    if isinstance(x, dict):
        x = x.get("raw")
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if np.isfinite(x) else None


def _trend_one(s, crumb, sym, asof_ym="0000-00"):
    r = s.get("https://query2.finance.yahoo.com/v10/finance/quoteSummary/" + sym.replace(".", "-"),
              params={"modules": "earningsTrend,earningsHistory,calendarEvents,defaultKeyStatistics", "crumb": crumb}, timeout=EST_TIMEOUT)
    if r.status_code == 404:
        return {}
    if r.status_code != 200:
        raise RuntimeError(f"HTTP{r.status_code}")
    res = ((r.json().get("quoteSummary") or {}).get("result") or [None])[0] or {}
    tr = {t.get("period"): t for t in ((res.get("earningsTrend") or {}).get("trend") or [])}
    yrs = []
    for per in ("0y", "+1y"):
        t = tr.get(per) or {}
        yrs.append((str(t.get("endDate") or "")[:7] or None, _yv((t.get("earningsEstimate") or {}).get("avg"))))
    # 실적이 이미 발표된 분기(earningsHistory)가 0y 결산월 이후까지 있으면, 추정치는 다음 해로 넘어갔는데
    # endDate 표기만 1년 늦게 남은 것(예: 마이크론 10월 — 0y=176 은 FY27, +1y=206 은 FY28) → 결산월 +12개월
    done = [_yv(h.get("quarter")) for h in ((res.get("earningsHistory") or {}).get("history") or [])
            if _yv(h.get("epsActual")) is not None]
    done = [x for x in done if x]
    last_q = datetime.fromtimestamp(max(done), timezone.utc).strftime("%Y-%m") if done else None
    if yrs[0][0] and last_q and last_q >= yrs[0][0]:
        yrs = [(f"{int(p[:4]) + 1}{p[4:]}" if p else None, v) for p, v in yrs]
        _est_note("us", "yahoo", "결산월표기1년늦음→보정")
    # 0y 결산월이 기준월보다 앞이면(회계연도는 끝났는데 실적 발표 전이라 야후가 아직 안 넘긴 경우)
    # 진행 중인 회계연도는 +1y — FY1 = +1y, FY2 는 야후에 없음
    if yrs[0][0] and yrs[0][0] < asof_ym:
        yrs = yrs[1:]
        _est_note("us", "yahoo", "0y결산지남→+1y를FY1로")
    out = {}
    # 다음 실적 발표일(calendarEvents) — 돌파 매매는 발표일을 끼면 갭 위험. 지난 날짜는 버린다
    ed = [_yv(x) for x in (((res.get("calendarEvents") or {}).get("earnings") or {}).get("earningsDate") or [])]
    today = datetime.now(timezone.utc).date()
    ed = sorted(d for d in (datetime.fromtimestamp(x, timezone.utc).date() for x in ed if x) if d >= today - timedelta(days=1))
    if ed:
        out["earn"] = ed[0].isoformat()
    # 공매도 잔고(월 2회 갱신) — 유통주식 대비 %·숏 커버 일수(days to cover). 숏 스퀴즈 위험 판단용
    ks = res.get("defaultKeyStatistics") or {}
    si, dtc = _yv(ks.get("shortPercentOfFloat")), _yv(ks.get("shortRatio"))
    if si is not None:
        out["si"] = si * 100
    if dtc is not None:
        out["dtc"] = dtc
    if yrs and yrs[0][1] is not None:
        out["fy1"] = yrs[0][1]
        if yrs[0][0]:
            out["fy_end"] = yrs[0][0]
        if len(yrs) > 1 and yrs[1][1] is not None:
            out["fy2"] = yrs[1][1]
    return out


def yahoo_trend(s, crumb, symbols, asof=None, workers=8):
    """quoteSummary earningsTrend — 0y(올해 회계연도)·+1y(내년) 추정 EPS 와 올해 결산일.
    50종목 배치로 나눠 병렬 조회, 실패 시 1회 재시도, 처음 EST_PROBE 번 모두 실패하면 중단(차단기)."""
    out, tried = {}, [0]
    dead = threading.Event()

    def one(sym):
        if dead.is_set():
            return
        for k in range(2):
            try:
                with _EST_LOCK:
                    tried[0] += 1
                d = _trend_one(s, crumb, sym, (asof or "0000-00")[:7])
                if d.get("fy1") is not None:
                    with _EST_LOCK:
                        out[sym] = d
                    _est_inc("us", "yahoo")
                else:
                    extra = {k: d[k] for k in ("earn", "si", "dtc") if d.get(k) is not None}
                    if extra:
                        with _EST_LOCK:
                            out[sym] = extra
                    _est_note("us", "yahoo", "추정없음")
                if d.get("earn"):
                    _est_inc("us", "실적일")
                return
            except Exception as e:
                _est_note("us", "yahoo", e)
                if k == 0:
                    time.sleep(1.0)
        with _EST_LOCK:
            if not out and tried[0] >= EST_PROBE and not dead.is_set():
                dead.set()
                print(f"  [us] earningsTrend 차단: 처음 {tried[0]}번 시도에서 한 번도 못 받음", flush=True)

    for i in range(0, len(symbols), 50):
        if dead.is_set():
            _est_note("us", "yahoo", f"차단기로 {len(symbols) - i}종목 건너뜀")
            break
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(one, symbols[i:i + 50]))
        time.sleep(0.3)
    return out


def _fn_period(h):
    m = re.search(r"(\d{4})[./](\d{2})", h or "")
    if not m:
        return None, False
    return f"{m.group(1)}-{m.group(2)}", ("(E)" in h or "추정" in h)


def fnguide_fy(s, code, asof_ym):
    """FnGuide 기업 메인(SVD_Main.asp) Financial Highlight 연간 표에서 추정(E) EPS 와 결산월.
    연결(highlight_D_Y)이 없으면 별도(highlight_B_Y). FY1 = 결산월이 기준월 이후인 첫 추정 연도, FY2 = 그다음 해."""
    from bs4 import BeautifulSoup
    soup = None
    for host in _FN_HOSTS:                                  # 처음 통한 주소를 앞으로 당겨 계속 쓴다
        r = s.get(host + "/SVO2/ASP/SVD_Main.asp",
                  params={"pGB": "1", "gicode": "A" + code, "cID": "", "MenuYn": "Y", "ReportGB": "",
                          "NewMenuID": "101", "stkGb": "701"}, timeout=10,
                  headers={"Referer": host + "/SVO2/ASP/SVD_Main.asp?pGB=1&gicode=A005930"})
        if r.status_code != 200:
            raise RuntimeError(f"HTTP{r.status_code}")
        r.encoding = "utf-8"
        soup = BeautifulSoup(r.text, "lxml")
        _fn_sample(code, r, soup)
        if soup.select_one("#highlight_D_Y") or soup.select_one("#highlight_B_Y"):
            if host != _FN_HOSTS[0]:
                with _EST_LOCK:
                    _FN_HOSTS.remove(host)
                    _FN_HOSTS.insert(0, host)
            break
    for sel in ("#highlight_D_Y table", "#highlight_B_Y table"):
        d = _fy_from_table(soup.select_one(sel), asof_ym)
        if d is not None:
            return d
    raise ValueError("표 없음")


def _fy_from_table(tbl, asof_ym):
    """연간 재무요약 표 → {fy1, fy2, fy_end}. 표 모양이 아니면 None, 추정 연도가 없으면 {}."""
    if tbl is None:
        return None
    cols = []
    for tr in tbl.select("thead tr"):
        c = [_fn_period(th.get_text(" ", strip=True)) for th in tr.find_all("th")]
        if sum(1 for p, _ in c if p) >= 2:
            cols = [x for x in c if x[0]]
    if not cols:
        return None
    eps = None
    for tr in tbl.select("tbody tr"):
        th = tr.find("th")
        if th and re.sub(r"\s+", "", th.get_text(" ", strip=True)).startswith("EPS"):
            tds = tr.find_all("td")[-len(cols):]
            eps = [_fnum(td.get_text(strip=True)) for td in tds]
            break
    if not eps or len(eps) != len(cols):
        return None
    fut = [(p, v) for (p, e), v in zip(cols, eps) if e and v is not None and p >= asof_ym]
    if not fut:
        return {}
    d = {"fy1": fut[0][1], "fy_end": fut[0][0]}
    if len(fut) > 1:
        y1, m1 = int(fut[0][0][:4]), int(fut[0][0][5:7])
        y2, m2 = int(fut[1][0][:4]), int(fut[1][0][5:7])
        if (y2 - y1) * 12 + m2 - m1 == 12:
            d["fy2"] = fut[1][1]
    return d


def wise_fy(s, code, asof_ym):
    """WiseReport(네이버 기업정보) 재무요약 연간 표의 추정(E) EPS·결산월 — FnGuide 와 같은 컨센서스."""
    from bs4 import BeautifulSoup
    ref = "https://navercomp.wisereport.co.kr/v2/company/c1010001.aspx?cmp_cd=" + code
    page = s.get(ref, timeout=10, headers={"Referer": "https://finance.naver.com/"}).text
    enc = re.search(r"encparam\s*:\s*['\"]([^'\"]+)", page)
    cid = re.search(r"\bid\s*:\s*['\"]([^'\"]+)", page)
    if not enc:
        raise ValueError("encparam 없음")
    params = {"cmp_cd": code, "fin_typ": "0", "freq_typ": "Y", "encparam": enc.group(1)}
    if cid:
        params["id"] = cid.group(1)
    r = s.get("https://navercomp.wisereport.co.kr/v2/company/ajax/cF1001.aspx", params=params, timeout=10,
              headers={"Referer": ref, "X-Requested-With": "XMLHttpRequest"})
    if r.status_code != 200:
        raise RuntimeError(f"HTTP{r.status_code}")
    r.encoding = "utf-8"
    best = None
    for tbl in BeautifulSoup(r.text, "lxml").select("table"):
        d = _fy_from_table(tbl, asof_ym)
        if d is not None and (best is None or (d and not best)):
            best = d
    if best is None:
        raise ValueError("표 없음")
    return best


FN_SAMPLE = []
_FN_HOSTS = ["https://comp.fnguide.com", "http://comp.fnguide.com", "https://asp01.fnguide.com"]


def _fn_sample(code, r, soup):
    """처음 2종목의 응답 모양을 diag 에 남긴다 — 표를 못 찾을 때 원인 확인용."""
    if len(FN_SAMPLE) >= 3:
        return
    hl = soup.select_one("#highlight_D_Y") or soup.select_one("#highlight_B_Y")
    heads = [th.get_text(" ", strip=True)[:14] for th in (hl.select("thead th") if hl else [])][:12]
    eps = ""
    if hl:
        for tr in hl.select("tbody tr"):
            th = tr.find("th")
            if th and "EPS" in th.get_text():
                eps = th.get_text(" ", strip=True)[:12] + ":" + "/".join(td.get_text(strip=True) for td in tr.find_all("td"))[:90]
                break
    title = soup.title.get_text(strip=True)[:30] if soup.title else ""
    ids = [x.get("id") for x in soup.select("[id^=highlight]")][:6]
    body = ""
    if not ids:                                              # 표 없는 작은 응답 — 본문(스크립트 포함) 앞부분
        body = " body=" + re.sub(r"\s+", " ", r.text)[:420]
    FN_SAMPLE.append(f"{r.url[:60]} HTTP{r.status_code} {len(r.text)}B title={title!r} ids={ids} th={heads} {eps}{body}")


def _fnum(x):
    x = (x or "").replace(",", "").strip()
    try:
        v = float(x)
    except ValueError:
        return None
    return v if np.isfinite(v) else None


def kr_estimates(codes, asof, workers=4):
    """국내 FY1·FY2 추정 EPS — FnGuide 실시간 → 실패 종목은 canslim 캐시(output/canslim_kr.json 의 fe)."""
    import requests
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                    "(KHTML, like Gecko) Chrome/125.0 Safari/537.36",
                      "Accept-Language": "ko-KR,ko;q=0.9",
                      "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"})
    try:                                                     # 첫 화면을 먼저 열어 세션 쿠키를 받는다
        s.get("https://comp.fnguide.com/", timeout=10)
    except Exception as e:
        _est_note("kr", "fnguide첫화면", e)
    ym = asof[:7]
    out = {}

    def run(name, fn, todo):
        """출처 하나로 todo 종목을 50개 배치 병렬 조회 — 1회 재시도, 처음 EST_PROBE 번 모두 실패하면 중단."""
        got, tried, dead = [0], [0], threading.Event()

        def one(code):
            if dead.is_set():
                return
            for k in range(2):
                try:
                    with _EST_LOCK:
                        tried[0] += 1
                    d = fn(s, code, ym)
                    if d.get("fy1") is not None:
                        d["src"] = name
                        with _EST_LOCK:
                            out[code] = d
                            got[0] += 1
                        _est_inc("kr", name)
                    else:
                        _est_note("kr", name, "추정없음")
                    return
                except Exception as e:
                    _est_note("kr", name, e)
                    if k == 0:
                        time.sleep(1.0)
            with _EST_LOCK:
                if not got[0] and tried[0] >= EST_PROBE and not dead.is_set():
                    dead.set()
                    print(f"  [kr] {name} 차단: 처음 {tried[0]}번 시도에서 한 번도 못 받음", flush=True)

        for i in range(0, len(todo), 50):
            if dead.is_set():
                _est_note("kr", name, f"차단기로 {len(todo) - i}종목 건너뜀")
                break
            with ThreadPoolExecutor(max_workers=workers) as ex:
                list(ex.map(one, todo[i:i + 50]))
            if i and i % 400 == 0:
                print(f"  [kr] {name} 추정치 {i}/{len(todo)} … 성공 {got[0]}", flush=True)

    run("fnguide", fnguide_fy, list(codes))
    run("wisereport", wise_fy, [c for c in codes if c not in out])     # FnGuide 가 막히면(액션 IP) 같은 컨센서스를 WiseReport 로

    # 보조: canslim 이 WiseReport·FnGuide 에서 받아 둔 연간 추정치
    try:
        cs = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", "canslim_kr.json"),
                            encoding="utf-8")).get("p") or {}
    except Exception:
        cs = {}
    for code in codes:
        if code in out:
            continue
        fe = [(p, v) for p, v in ((cs.get(code) or {}).get("fe") or []) if v is not None and p >= ym]
        if fe:
            d = {"fy1": fe[0][1], "fy_end": fe[0][0], "src": "canslim"}
            if len(fe) > 1 and int(fe[1][0][:4]) - int(fe[0][0][:4]) == 1 and fe[1][0][5:] == fe[0][0][5:]:
                d["fy2"] = fe[1][1]
            out[code] = d
            _est_inc("kr", "canslim")
    return out


DART_KEY = os.getenv("DART_API_KEY", "").strip()


def _dart_list(s, bgn, end, page):
    r = s.get("https://opendart.fss.or.kr/api/list.json", timeout=15,
              params={"crtfc_key": DART_KEY, "bgn_de": bgn, "end_de": end, "pblntf_ty": "I",
                      "pblntf_detail_ty": "I002", "page_no": page, "page_count": 100})
    js = r.json()
    if js.get("status") not in ("000", "013"):            # 013 = 조회된 데이터 없음
        raise RuntimeError(f"DART {js.get('status')} {js.get('message', '')[:40]}")
    return js.get("list") or [], int(js.get("total_page") or 1)


def kr_earn_next(hist, asof):
    """과거 잠정실적 발표일들 → 다음 발표일 추정. 후보 = 각 발표일 +1년, 마지막 발표 +91일 주기 — 그중 가장 가까운 미래."""
    a = datetime.strptime(asof, "%Y-%m-%d").date()
    ds = sorted(set(hist))
    cand = [d.replace(year=d.year + 1) if not (d.month == 2 and d.day == 29) else d + timedelta(days=365) for d in ds]
    if ds:                                                 # 분기 주기(마지막 발표 +91일)도 후보 — 작년 같은 분기 기록이 없을 때
        n = ds[-1] + timedelta(days=91)
        while n <= a:
            n += timedelta(days=91)
        cand.append(n)
    fut = [d for d in cand if d > a]
    return min(fut) if fut else None


def kr_earn_dates(codes, asof):
    """OpenDART 공정공시(I002) 중 '영업(잠정)실적' 공시일(최근 13개월)로 다음 실적 발표일을 추정한다.
    DART_API_KEY 가 없으면 건너뛴다(무료 발급: opendart.fss.or.kr). 회사 지정 없이 조회하면 기간이 3개월로 제한돼 나눠 받는다."""
    if not DART_KEY:
        EST_STAT.setdefault("kr", {}).setdefault("err", {})["DART:키없음(DART_API_KEY)"] = 1
        return {}
    import requests
    s = requests.Session()
    a = datetime.strptime(asof, "%Y-%m-%d").date()
    want, hist = set(codes), {}
    end = a
    for _ in range(5):                                      # 3개월 × 5 = 15개월
        bgn = end - timedelta(days=89)
        page, tot = 1, 1
        while page <= tot and page <= 60:
            try:
                rows, tot = _dart_list(s, bgn.strftime("%Y%m%d"), end.strftime("%Y%m%d"), page)
            except Exception as e:
                _est_note("kr", "DART", e)
                break
            for x in rows:
                nm, sc = str(x.get("report_nm", "")), str(x.get("stock_code", "")).strip()
                if sc in want and "잠정" in nm and "실적" in nm and "정정" not in nm:
                    try:
                        hist.setdefault(sc, []).append(datetime.strptime(x["rcept_dt"], "%Y%m%d").date())
                    except Exception:
                        pass
            page += 1
            time.sleep(0.1)
        end = bgn - timedelta(days=1)
    out = {}
    for sc, ds in hist.items():
        n = kr_earn_next(ds, asof)
        if n:
            out[sc] = n.isoformat()
    _est_inc("kr", "DART실적일")
    EST_STAT["kr"]["DART실적일"] = len(out)
    return out


def est_diag(mk, rows):
    full = sum(1 for r in rows if r.get("fwd_eps") is not None and not r.get("ntm_partial"))
    part = sum(1 for r in rows if r.get("fwd_eps") is not None and r.get("ntm_partial"))
    st = EST_STAT.get(mk, {})
    src = " ".join(f"{k}={v}" for k, v in st.items() if k != "err") or "없음"
    err = ",".join(f"{k}={v}" for k, v in sorted((st.get("err") or {}).items(), key=lambda x: -x[1])[:6]) or "없음"
    return (f"NTM: FY1+FY2 {full}개 / FY1만 {part}개 / 없음 {len(rows) - full - part}개 · "
            f"출처별 성공[{src}] · 오류[{err}]"
            + (" · FnGuide응답[" + " | ".join(FN_SAMPLE) + "]" if mk == "kr" and FN_SAMPLE else ""))


def _read_consensus(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", name)
    if not os.path.exists(path):
        return {}, "파일없음"
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except Exception as e:
        return {}, f"읽기실패:{type(e).__name__}"
    m = d.get("map") or {}
    return m, f"{len(m)}종목(생성 {str(d.get('generated_at'))[:10]})"


def load_consensus_kr():
    """국내 컨센서스 = 수동(output/consensus_kr.json, make_consensus_kr.py) +
    자동(output/consensus_auto_kr.json, canslim_data.py). 종목·필드 단위로 머지하고,
    같은 종목의 같은 필드가 둘 다 있으면 수동 파일 값을 쓴다."""
    man, mnote = _read_consensus("consensus_kr.json")
    auto, anote = _read_consensus("consensus_auto_kr.json")
    m = {}
    for src in (auto, man):                                 # 수동을 나중에 덮어써 우선시
        for t, v in src.items():
            if isinstance(v, dict):
                m.setdefault(t, {}).update({k: x for k, x in v.items() if x is not None})
    return m, f"{len(m)}종목[수동 {mnote} · 자동 {anote}]"


def previous_universe(market):
    """직전 산출물에서 종목 목록을 복원한다 (리스팅 조회가 깨졌을 때의 안전망)."""
    path = f"output/universe_{market}.json"
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return None
    rows = d.get("rows") or []
    if not rows:
        return None
    return pd.DataFrame([{
        "ticker": r.get("ticker", ""),
        "name": r.get("name", ""),
        "mcap": r.get("mcap"),
        "value": r.get("value"),
        "sector": r.get("sector", ""),
    } for r in rows if r.get("ticker")])


def attach_valuation(market, rows, asof=None):
    """실적 기반 밸류에이션을 붙인다. 실패해도 나머지 지표는 그대로 살린다.
    선행 PER·EPS 는 전 종목 NTM(기준일부터 12개월) — FY1·FY2 추정 EPS 를 남은 개월 수로 가중."""
    notes = []
    fund, fwd, hist = {}, {}, {}
    asof = (asof or datetime.now(KST).strftime("%Y-%m-%d"))[:10]
    kr_earn = {}
    est = _EST_CACHE.get(market)
    fresh = est is None
    if fresh:
        est = {}
        EST_STAT[market] = {}

    if market == "kr":
        # 액션 러너 IP 에서는 KRX 실적 화면이 4변형 모두 400 'LOGOUT' — 기본은 건너뛰고 파일로 간다
        if os.getenv("KRX_FUND", "0") != "0":
            try:
                fund, note = krx_fundamental()
                notes.append(f"KRX실적={len(fund)}종목{note}")
            except Exception as e:
                notes.append(f"KRX실적=예외:{type(e).__name__}:{str(e)[:50]}")
        else:
            notes.append("KRX실적=건너뜀(KRX_FUND=0)")
        fwd, fnote = load_consensus_kr()
        notes.append(f"컨센서스={fnote}")
        if fresh and os.getenv("NTM_EST", "1") != "0":
            try:
                est = kr_estimates([r["ticker"] for r in rows], asof)
            except Exception as e:
                _est_note("kr", "fnguide", e)
        try:
            kr_earn = _EST_CACHE.get("kr_earn")
            if kr_earn is None:
                kr_earn = _EST_CACHE["kr_earn"] = kr_earn_dates([r["ticker"] for r in rows], asof)
        except Exception as e:
            kr_earn = {}
            _est_note("kr", "DART", e)
        if not fund:      # KRX 가 막히면 커밋해 둔 EPS·BPS 로 주가에서 직접 계산
            fund, bnote = load_fundamental_file()
            notes.append(f"파일실적={len(fund)}종목({bnote})")
        if fund and os.getenv("PER_BAND", "1") != "0" and os.getenv("KRX_FUND", "0") != "0":   # PER 이력도 KRX 화면
            try:
                hist, hnote = krx_per_history()
                notes.append(f"PER이력={len(hist)}종목{hnote}")
            except Exception as e:
                notes.append(f"PER이력=예외:{type(e).__name__}:{str(e)[:50]}")
    else:
        try:
            fund, ynotes = yahoo_fundamentals([r["ticker"] for r in rows],
                                              est if fresh and os.getenv("NTM_EST", "1") != "0" else None, asof)
            notes.append("Yahoo=" + " ".join(ynotes))
        except Exception as e:
            notes.append(f"Yahoo=예외:{type(e).__name__}:{str(e)[:50]}")

    if fresh and est:
        _EST_CACHE[market] = est

    def pick(d, k):
        v = d.get(k)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if np.isfinite(v) and v != 0 else None

    for r in rows:
        f = fund.get(r["ticker"]) or {}
        per, pbr = pick(f, "per"), pick(f, "pbr")
        eps, bps = pick(f, "eps"), pick(f, "bps")
        px = r.get("price")
        if per is None and eps and eps > 0 and px:
            per = px / eps                      # 커밋된 EPS + 오늘 주가
        if pbr is None and bps and bps > 0 and px:
            pbr = px / bps
        if pick(f, "dvd") is None and pick(f, "dps") and px:
            f = dict(f, dvd=pick(f, "dps") / px * 100)
        # 적자(음수 PER)와 이익이 0 에 가까워 튀는 값(PER 500↑, PBR 100↑)은 비교에 쓸 수 없어 비움
        r["per"] = _r(per) if per and 0 < per <= 500 else None
        r["pbr"] = _r(pbr) if pbr and 0 < pbr <= 100 else None
        r["eps"] = _r(eps, 0)
        r["bps"] = _r(bps, 0)
        r["dvd_yld"] = _r(pick(f, "dvd"))
        # ROE = EPS / BPS — KRX·Yahoo 둘 다 같은 정의로 계산된다
        roe = eps / bps * 100 if eps is not None and bps and bps > 0 else None
        r["roe"] = _r(roe) if roe is not None and abs(roe) <= 150 else None   # 자본잠식 직전 등 극단값 제외
        if market == "us" and pick(f, "mcap") and not r.get("mcap"):
            r["mcap"] = _r(pick(f, "mcap"), 0)

        # NTM 선행 — FY1·FY2 추정치. 국내는 추정치를 못 받으면 컨센서스 파일 값을 FY1 으로(내년은 비움)
        e = est.get(r["ticker"]) or {}
        fy1, fy2, fy_end = pick(e, "fy1"), pick(e, "fy2"), e.get("fy_end")
        if fy1 is None and market == "kr":
            fy1, fy2, fy_end = pick(fwd.get(r["ticker"]) or {}, "fwd_eps"), None, None
            if fy1 is not None:
                _est_inc("kr", "consensus파일")
        fe, _m, part = ntm_eps(fy1, fy2, fy_end, asof)
        dec = 0 if market == "kr" else 2
        r["fy1_eps"], r["fy2_eps"], r["fy_end"] = _r(fy1, dec), _r(fy2, dec), fy_end
        r["ntm_partial"] = bool(part) if fe is not None else False
        r["ntm_m"] = _m
        r["short_float"] = _r(pick(e, "si"), 1)               # 공매도 잔고(유통주식 대비 %, 미국)
        r["short_dtc"] = _r(pick(e, "dtc"), 1)                # 숏 커버 일수
        ed = e.get("earn") or (kr_earn.get(r["ticker"]) if market == "kr" else None)   # 다음 실적 발표일
        r["earn_date"] = ed
        r["earn_days"] = (datetime.strptime(ed, "%Y-%m-%d").date() - datetime.strptime(asof, "%Y-%m-%d").date()).days if ed else None
        r["earn_est"] = bool(market == "kr" and ed)           # 국내는 작년 같은 분기 발표일로 추정
        fp = px / fe if fe and fe > 0 and px else None
        r["fwd_per"] = _r(fp) if fp and 0 < fp <= 500 else None
        r["fwd_eps"] = _r(fe, dec)
        # 이익 개선폭: 선행 EPS 가 후행 EPS 대비 얼마나 늘어나는가
        g = (fe / eps - 1) * 100 if fe is not None and eps and eps > 0 else None
        r["eps_growth"] = _r(g) if g is not None and -100 <= g <= 500 else None   # 기저효과로 튀는 값 제외

        # 52주 PER 밴드 내 위치
        hs = hist.get(r["ticker"]) or []
        if r["per"] and len(hs) >= 4:
            lo, hi = min(hs + [r["per"]]), max(hs + [r["per"]])
            r["per_pos"] = _r((r["per"] - lo) / (hi - lo) * 100, 1) if hi > lo else None
        else:
            r["per_pos"] = None

    # 업종 대비 (같은 업종 중앙값 = 100)
    for key, out in (("per", "per_vs_sec"), ("pbr", "pbr_vs_sec")):
        by = {}
        for r in rows:
            if r.get(key):
                by.setdefault(r["sector"], []).append(r[key])
        med = {k: sorted(v)[len(v) // 2] for k, v in by.items() if len(v) >= 3}
        for r in rows:
            m = med.get(r["sector"])
            r[out] = _r(r[key] / m * 100) if r.get(key) and m else None

    filled = sum(1 for r in rows if r.get("per") is not None)
    notes.append(f"PER채움={filled}/{len(rows)}")
    notes.append(est_diag(market, rows) + ("" if fresh else " (재수집 — 추정치 재사용)"))
    print(f"[{market}] 밸류에이션: " + " | ".join(notes))
    return notes


SERIES_DAYS = int(os.getenv("SERIES_DAYS", "250"))
OHLC_DAYS   = int(os.getenv("OHLC_DAYS", "150"))   # 캔들로 그릴 구간


def build_series(market, data, rows):
    """차트용 일봉 시계열. 종가·거래량만 압축해 담고, 이동평균·볼린저는
    브라우저가 직접 계산한다(전송량 1/5). 250봉을 실어야 120봉 화면에서
    MA120·BB150 이 끊기지 않는다."""
    keep = {r["ticker"] for r in rows}
    # 날짜 축은 가장 봉이 많은 종목 기준으로 하나만 싣는다 (휴장일은 시장 공통)
    base = None                                           # 마지막 날짜가 가장 늦고, 그중 봉이 가장 많은 종목
    for t, d in data.items():
        if t in keep and len(d) and (base is None or (d.index[-1], len(d)) > (base.index[-1], len(base))):
            base = d
    if base is None:
        return None
    dates = [x.strftime("%y%m%d") for x in base.index[-SERIES_DAYS:]]

    def enc_close(v):
        return str(int(round(v))) if abs(v) >= 100 else str(round(float(v), 2))

    def enc_delta(v, base):
        """시가·고가·저가는 종가와의 차이만 싣는다 — 자릿수가 3~4 로 줄어 용량이 1/2 이하."""
        d = v - base
        return str(int(round(d))) if abs(base) >= 100 else str(round(float(d), 2))

    out = {}
    for t, d in data.items():
        if t not in keep or len(d) < MIN_BARS:
            continue
        w = d.iloc[-SERIES_DAYS:]
        c = w["Close"].astype(float)
        ok = np.isfinite(c)
        w, c = w[ok], c[ok]
        if len(c) < MIN_BARS:
            continue
        v = w["Volume"].astype(float).fillna(0)
        o = w["Open"].astype(float)
        h = w["High"].astype(float)
        l = w["Low"].astype(float)
        k = min(OHLC_DAYS, len(c))
        rec = {
            "c": ",".join(enc_close(x) for x in c),
            "v": ",".join(str(int(round(x / 1000))) for x in v),   # 천주 단위
        }
        cs = c.iloc[-k:]
        for key, ser in (("o", o), ("h", h), ("l", l)):
            sv = ser.iloc[-k:]
            vals = []
            for i in range(k):
                x, base = sv.iloc[i], cs.iloc[i]
                vals.append(enc_delta(x, base) if np.isfinite(x) else "0")
            rec[key] = ",".join(vals)
        rec["k"] = k
        if t in ETF_SET:
            rec["e"] = 1                                    # ETF — 화면의 시장 건전도·RS 계산에서 뺀다
        out[t] = rec
    return {"market": market, "dates": dates, "days": SERIES_DAYS, "ohlc_days": OHLC_DAYS,
            "generated_at": datetime.now(KST).isoformat(timespec="seconds"),
            "count": len(out), "s": out}


def probe_tail(codes):
    """보강 경로 점검: 정상 데이터에서 마지막 봉을 일부러 지우고 야후 차트·Stooq 가 그 날짜를 되살리는지 본다."""
    out = []
    for code in codes:
        d = _fetch_ohlcv(code)
        if d is None or len(d) < 5:
            continue
        cut, gone = d.iloc[:-1], _last(d)
        for name, fn in (("chart", _yahoo_tail), ("stooq", _stooq_tail)):
            try:
                d2 = fn(code, cut)
                got = _last(d2) if d2 is not None else None
                c2 = float(d2["Close"].iloc[-1]) if d2 is not None else None
                out.append(f"{name}:{code} {'OK' if got == gone else '실패'}(지운 {gone} → {got}"
                           + (f", 종가 {c2:.2f} vs FDR {float(d['Close'].iloc[-1]):.2f}" if got == gone else "") + ")")
            except Exception as e:
                out.append(f"{name}:{code} 예외 {type(e).__name__}:{str(e)[:50]}")
    for o in out:
        print("  [probe] " + o, flush=True)
    return out


def run_market(market, uni):
    print(f"[{market}] universe = {len(uni):,}")
    data, failed = {}, 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        fut = {ex.submit(fetch_ohlcv, t): t for t in uni["ticker"]}
        for i, f in enumerate(as_completed(fut), 1):
            t = fut[f]
            try:
                d = f.result()
            except Exception:
                d = None
            if d is None:
                failed += 1
            else:
                data[t] = d
            if i % 200 == 0:
                print(f"  [{market}] {i}/{len(fut)}")
    print(f"[{market}] fetched ok={len(data):,} failed={failed:,}")
    if market == "us":
        print(f"[{market}] " + tail_diag())

    rows, thin = [], 0
    for _, r in uni.iterrows():
        d = data.get(r["ticker"])
        if d is None:
            continue
        if market == "kr":                                  # 20거래일 평균 거래대금(억)
            tail = d.iloc[-20:]
            avg = float((tail["Close"].astype(float) * tail["Volume"].astype(float)).mean()) / 1e8
            need = MIN_VAL_KR * (KEEP_VAL if r["ticker"] in PREV_KR else 1.0)
            if not np.isfinite(avg) or avg < need:
                thin += 1
                continue
        m = compute_metrics(d)
        if not m:
            continue
        m["ticker"] = r["ticker"]
        m["is_etf"] = r["ticker"] in ETF_SET
        m["name"] = r["name"]
        m["sector"] = _safe_str(r.get("sector"))
        mc, vl = r.get("mcap"), r.get("value")
        if market == "kr" and _kr_intraday():
            vl = np.nan                                     # 리스팅 거래대금은 장중 누적치 — 마지막 확정 봉으로
        rp = r.get("ref_px")
        if pd.notna(mc) and pd.notna(rp) and rp:              # 참조 파일 시총 → 오늘 종가 비율로 맞춘다
            mc = mc * float(d["Close"].iloc[-1]) / float(rp)
        m["mcap"] = _r(mc, 0) if pd.notna(mc) else None
        # 거래대금이 리스팅에 없으면 마지막 봉으로 추정
        if pd.notna(vl):
            m["value"] = _r(vl, 0)
        else:
            last = d.iloc[-1]
            div = 1e8 if market == "kr" else 1e6
            m["value"] = _r(float(last["Close"]) * float(last["Volume"]) / div, 0)
        rows.append(m)

    rows.sort(key=lambda x: (x.get("value") or 0), reverse=True)
    if market == "kr":
        if _kr_intraday():
            DIAG["kr_market"] = DIAG.get("kr_market", []) + ["장중 실행 — 당일 미완성 봉 제외, 직전 거래일 종가 기준"]
        DIAG["kr_market"] = DIAG.get("kr_market", []) + [
            f"유니버스: 후보 {len(uni)} → 20일평균거래대금 {MIN_VAL_KR:g}억 미만 {thin} 제외 → {len(rows)}종목"
            f" (직전 {len(PREV_KR)}종목, 유지기준 시총·거래대금 {KEEP_CAP:.0%}·{KEEP_VAL:.0%})"]
        print("[kr] " + DIAG["kr_market"][-1])

    # 종목이 3개 미만인 꼬리 업종은 '기타' 로 묶는다 (섹터 화면이 잘게 부서지는 것 방지)
    cnt = {}
    for r in rows:
        k = _safe_str(r.get("sector"))
        r["sector"] = k
        cnt[k] = cnt.get(k, 0) + 1
    for r in rows:
        k = r["sector"]
        r["sector"] = k if k and cnt.get(k, 0) >= 3 else ("기타" if k else "미분류")
    print(f"[{market}] 섹터 {len(set(r['sector'] for r in rows))}개")

    asof = END
    try:
        keep_t = {r["ticker"] for r in rows}
        ends = [d.index[-1] for t, d in data.items() if t in keep_t and len(d)]
        if ends:
            asof = max(ends).strftime("%Y-%m-%d")              # 데이터 기준일 = 마지막 봉 날짜
    except Exception:
        pass
    try:
        DIAG[market + "_valuation"] = attach_valuation(market, rows, asof)
    except Exception as e:
        traceback.print_exc()
        DIAG[market + "_valuation"] = [f"전체실패:{type(e).__name__}:{str(e)[:80]}"]

    global _SERIES
    try:
        _SERIES = build_series(market, data, rows)
        if _SERIES:
            print(f"[{market}] 차트 시계열 {_SERIES['count']:,}종목 × {SERIES_DAYS}봉")
    except Exception as e:
        traceback.print_exc()
        _SERIES = None

    # 미국은 시총·거래대금 단위가 백만달러
    sch = [dict(s) for s in SCHEMA]
    if market == "us":
        for s in sch:
            if s["key"] in ("mcap", "value"):
                s["unit"] = "M$"

    # 절반도 못 채운 지표는 스키마에서 뺀다 — 필터를 걸면 전 종목이 사라지기 때문.
    # (미국 종목 리스트에는 시가총액 컬럼이 없는 경우가 있다)
    # 밸류에이션은 예외: 컨센서스(선행 PER 등)는 애널리스트가 다루는 종목에만 있어 원래 절반을 못 넘는다.
    if rows:
        keep = []
        for s in sch:
            filled = sum(1 for r in rows if r.get(s["key"]) is not None)
            need = 0.15 if s.get("group") in ("밸류에이션", "이벤트") else 0.5   # 국내 실적일(DART)·공매도는 일부 종목만 있다
            if s["type"] == "bool" or filled / len(rows) >= need:
                keep.append(s)
            else:
                print(f"[{market}] 스키마에서 제외: {s['label']} (채움률 {filled/len(rows)*100:.0f}%)")
        sch = keep

    # 기준일은 실행일이 아니라 실제 마지막 봉의 날짜여야 한다.
    # 장 시작 전(아침 07:40 실행)에는 마지막 봉이 전 영업일이므로,
    # END(오늘)를 쓰면 전일 종가에 오늘 날짜가 붙어 "종가가 안 바뀐다" 로 보인다.
    last_day = END
    try:
        ends = [d.index[-1] for t, d in data.items() if t in {r["ticker"] for r in rows} and len(d)]
        if ends:
            last_day = max(ends).strftime("%Y-%m-%d")
    except Exception:
        pass

    return {
        "market": market,
        "date": last_day,
        "run_at": END,
        "generated_at": datetime.now(KST).isoformat(timespec="seconds"),
        "count": len(rows),
        "failed": failed,
        "params": {"bb_len": BB_LEN, "bb_k": BB_K},
        "diag": DIAG.get(market + "_sector", []) + DIAG.get(market + "_valuation", [])
                + DIAG.get(market + "_market", []) + ([tail_diag()] if market == "us" else []),
        "schema": sch,
        "rows": rows,
        "bt": _load_bt(market),
    }


def _load_bt(market):
    """backtest_masters.py 결과 요약 — 대시보드가 universe 파일로 함께 받는다(동기화 파일을 늘리지 않게)."""
    try:
        b = json.load(open(os.path.join("output", f"backtest_{market}.json"), encoding="utf-8"))
        b["curve"] = (b.get("curve") or [])[-60:]
        return b
    except Exception:
        return None


# ══════════════════════════════════════════════════════════════
def self_test():
    def F(c, o=None, v=None):
        c = np.asarray(c, float)
        o = np.asarray(o, float) if o is not None else c * 0.99
        v = np.asarray(v, float) if v is not None else np.full(len(c), 1e6)
        return pd.DataFrame({"Open": o, "High": np.maximum(c, o) * 1.005,
                             "Low": np.minimum(c, o) * 0.995, "Close": c, "Volume": v})

    up = np.linspace(100, 200, 300)
    m = compute_metrics(F(up))
    assert m["ma_align"] and not m["ma_align_rev"], "우상향인데 정배열이 아님"
    assert m["ma_align_s"], "우상향인데 단기 정배열이 아님"
    assert m["hi_gap252"] > -1.0, m["hi_gap252"]
    assert m["ma_above_cnt"] == 4 and m["obv_high"]
    assert m["streak_up"] >= 3 and m["rsi14"] > 60

    # 신고가: 당일 고가가 직전 기간 최고 고가를 넘으면 갱신
    assert m["is_hi252"] and m["is_hi20"], "우상향 종목인데 신고가로 안 잡힘"
    fall = F(up.copy())
    fall.loc[fall.index[-1], ["High", "Close", "Open"]] = float(up[-1]) * 0.9
    r = compute_metrics(fall)
    assert not r["is_hi252"] and not r["is_hi20"], "고가가 못 넘었는데 신고가로 잡힘"
    assert r["hi_gap252"] < -5

    dn = np.linspace(200, 100, 300)
    m2 = compute_metrics(F(dn, dn * 1.01))
    assert m2["ma_align_rev"] and not m2["ma_align"] and not m2["ma_align_s"], "우하향인데 역배열이 아님"
    assert m2["hi_gap252"] < -40 and m2["streak_up"] == 0

    flat = np.full(300, 100.0) + np.sin(np.arange(300) / 5)
    m3 = compute_metrics(F(flat))
    assert not m3["ma_align"] and not m3["ma_align_rev"]
    assert 0 <= m3["bb_pctb"] <= 100 or m3["bb_pctb"] is None

    v = np.full(300, 1e6); v[-1] = 5e6
    m4 = compute_metrics(F(up, None, v))
    assert 4.5 < m4["vol_x20"] < 5.5, m4["vol_x20"]

    assert list(obv_series(pd.Series([10, 11, 10, 12, 12.]),
                           pd.Series([100, 200, 300, 400, 500.]))) == [0, 200, -100, 300, 300]
    keys = {s["key"] for s in SCHEMA}
    VALUATION = {"per", "fwd_per", "pbr", "roe", "dvd_yld", "eps_growth",
                 "per_vs_sec", "pbr_vs_sec", "per_pos", "eps", "bps", "fwd_eps",
                 "fy1_eps", "fy2_eps", "fy_end", "ntm_partial", "earn_days", "earn_date", "short_float", "short_dtc", "is_etf"}
    # NTM EPS — 12월 결산·10월 기준 m=3, 마이크론(8월 결산, FY27 끝 2027-08) m=11
    v, mm, part = ntm_eps(100.0, 200.0, "2026-12", "2026-10-12")
    assert mm == 3 and abs(v - (0.25 * 100 + 0.75 * 200)) < 1e-9 and not part, (v, mm)
    v, mm, part = ntm_eps(120.0, 240.0, "2027-08", "2026-10-12")
    assert mm == 11 and abs(v - (11 / 12 * 120 + 1 / 12 * 240)) < 1e-9 and not part, (v, mm)
    v, mm, part = ntm_eps(100.0, None, "2026-12", "2026-10-12")
    assert v == 100.0 and part and mm == 3
    assert ntm_eps(100.0, 200.0, "2026-09", "2026-10-12")[:2] == (200.0, 0)    # 결산 지났으면 FY2 전부
    assert ntm_eps(100.0, 200.0, "2028-03", "2026-10-12")[:2] == (100.0, 12)   # 12개월 넘게 남으면 FY1 전부
    assert ntm_eps(None, 200.0, "2026-12", "2026-10-12")[0] is None
    # 야후 earningsTrend: 0y 결산월 표기가 발표 끝난 분기와 같으면 1년 늦은 표기 → +12개월 / 미발표면 +1y 가 FY1
    def _fake(hist):
        js = {"quoteSummary": {"result": [{
            "earningsTrend": {"trend": [{"period": "0y", "endDate": "2026-08-31", "earningsEstimate": {"avg": {"raw": 176.15}}},
                                        {"period": "+1y", "endDate": "2027-08-31", "earningsEstimate": {"avg": {"raw": 206.33}}}]},
            "earningsHistory": {"history": [{"quarter": {"raw": datetime(*q, tzinfo=timezone.utc).timestamp()},
                                             "epsActual": {"raw": 1.0}} for q in hist]}}]}}
        R = type("R", (), {"status_code": 200, "json": lambda self: js})
        return type("S", (), {"get": lambda self, *a, **k: R()})()
    d = _trend_one(_fake([(2026, 5, 31), (2026, 8, 31)]), "", "MU", "2026-10")
    assert d == {"fy1": 176.15, "fy2": 206.33, "fy_end": "2027-08"}, d
    assert abs(ntm_eps(d["fy1"], d["fy2"], d["fy_end"], "2026-10-09")[0] - (11 / 12 * 176.15 + 1 / 12 * 206.33)) < 1e-9
    assert _trend_one(_fake([(2026, 6, 30)]), "", "AAPL", "2026-10") == {"fy1": 206.33, "fy_end": "2027-08"}
    _fe = _fake([(2026, 6, 30)])
    _nxt = datetime.now(timezone.utc).replace(hour=12) + timedelta(days=9)
    _js = _fe.get().json()["quoteSummary"]["result"][0]
    _js["calendarEvents"] = {"earnings": {"earningsDate": [{"raw": int(_nxt.timestamp())}, {"raw": int((_nxt - timedelta(days=60)).timestamp())}]}}
    assert _trend_one(_fe, "", "AAPL", "2026-10")["earn"] == _nxt.date().isoformat()     # 지난 날짜는 버리고 다음 발표일
    EST_STAT.pop("us", None)
    from datetime import date as _d
    assert kr_earn_next([_d(2025, 10, 28), _d(2026, 1, 29), _d(2026, 4, 30), _d(2026, 7, 30)], "2026-10-12") == _d(2026, 10, 28)
    assert kr_earn_next([_d(2026, 7, 30)], "2026-10-12") == _d(2026, 10, 29)                   # 작년 기록 없으면 +91일
    missing = keys - set(m.keys()) - {"mcap", "value"} - VALUATION
    assert not missing, f"SCHEMA 에 있으나 계산되지 않는 지표: {missing}"
    # 밸류에이션 결합 — 적자·결측·업종 대비가 의도대로 처리되는지
    rows = [
        {"ticker": "A", "sector": "반도체", "price": 1000.0},
        {"ticker": "B", "sector": "반도체", "price": 2000.0},
        {"ticker": "C", "sector": "반도체", "price": 3000.0},
        {"ticker": "D", "sector": "반도체", "price": 4000.0},
    ]
    fake = {"A": {"per": 10, "pbr": 1.0, "eps": 100, "bps": 1000, "dvd": 2.0},
            "B": {"per": 20, "pbr": 2.0, "eps": 100, "bps": 1000, "dvd": 0},
            "C": {"per": -5, "pbr": 3.0, "eps": -50, "bps": 1000, "dvd": 0},
            "D": {"per": 30, "pbr": 4.0, "eps": 133, "bps": 1000, "dvd": 1.0}}
    _orig = globals()["krx_fundamental"]
    globals()["krx_fundamental"] = lambda day=None: (fake, "(테스트)")
    _orig_est, _orig_earn = globals()["kr_estimates"], globals()["kr_earn_dates"]
    globals()["kr_earn_dates"] = lambda codes, asof: {"A": "2026-10-20"}     # 자체 점검은 네트워크를 쓰지 않는다
    _EST_CACHE.pop("kr_earn", None)
    globals()["kr_estimates"] = lambda codes, asof: {"A": {"fy1": 80.0, "fy2": 160.0, "fy_end": "2026-12"},
                                                     "B": {"fy1": 50.0, "fy_end": "2026-12"}}
    _EST_CACHE.pop("kr", None)
    _env = {k: os.environ.get(k) for k in ("PER_BAND", "KRX_FUND")}
    os.environ.update(PER_BAND="0", KRX_FUND="1")              # 테스트 동안만 — 실제 실행 설정은 되돌린다
    try:
        attach_valuation("kr", rows, "2026-10-12")
    finally:
        globals()["krx_fundamental"] = _orig
        globals()["kr_estimates"] = _orig_est
        globals()["kr_earn_dates"] = _orig_earn
        _EST_CACHE.pop("kr", None)
        _EST_CACHE.pop("kr_earn", None)                     # 본 수집이 점검용 결과를 재사용하지 않게
        EST_STAT.pop("kr", None)
        for k, v in _env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    assert rows[2]["per"] is None, "적자 종목의 PER 이 남아 있음"
    assert rows[0]["roe"] == 10.0, rows[0]["roe"]
    assert rows[1]["per_vs_sec"] == 100.0, rows[1]["per_vs_sec"]   # 중앙값 20배
    assert rows[3]["per_vs_sec"] == 150.0, rows[3]["per_vs_sec"]
    assert rows[2]["per_vs_sec"] is None
    assert rows[0]["dvd_yld"] == 2.0 and rows[1]["dvd_yld"] is None
    # A: m=3 → 0.25×80 + 0.75×160 = 140 → PER 1000/140, 성장률 140/100−1
    assert rows[0]["fwd_eps"] == 140 and rows[0]["fwd_per"] == round(1000 / 140, 2) and not rows[0]["ntm_partial"]
    assert rows[0]["eps_growth"] == 40.0 and rows[0]["fy_end"] == "2026-12"
    assert rows[1]["fwd_eps"] == 50 and rows[1]["ntm_partial"] and rows[1]["fy2_eps"] is None
    assert rows[2]["fwd_eps"] is None and rows[2]["fwd_per"] is None
    assert rows[0]["earn_days"] == 8 and rows[0]["earn_est"] and rows[1]["earn_days"] is None   # 국내 실적일(추정) 반영

    print("self-test OK (11 cases)")


def main():
    self_test()
    os.makedirs("output", exist_ok=True)
    targets = os.getenv("MARKETS", "kr,us").split(",")
    for mk in [t.strip() for t in targets if t.strip()]:
        try:
            try:
                uni = universe_kr() if mk == "kr" else universe_us()
            except Exception as e:
                uni = previous_universe(mk)
                note = f"유니버스조회실패:{type(e).__name__}:{str(e)[:80]}"
                if uni is None or not len(uni):
                    raise
                note += f" → 직전 목록 {len(uni):,}종목으로 진행"
                print(note, file=sys.stderr)
                DIAG[mk + "_sector"] = DIAG.get(mk + "_sector", []) + [note]
            uni = add_etfs(mk, uni)
            if mk == "us":
                _tail_reset()
                probe = probe_tail(list(uni["ticker"][:TAIL_PROBE_N])) if TAIL_PROBE_N > 0 else []
                _tail_reset()
            payload = run_market(mk, uni)
            if mk == "us":
                tries = 0
                best = (TAIL["behind"], payload, _SERIES)          # 늦은 종목이 가장 적은 실행분을 쓴다
                while True:
                    late = TAIL["behind"] / max(1, TAIL["total"])
                    if late <= 0.5 or tries >= US_RETRY:
                        break
                    tries += 1
                    print(f"[us] 마지막 거래일 봉이 빠진 종목 {TAIL['behind']}/{TAIL['total']} ({late:.0%}) "
                          f"— {US_RETRY_WAIT:g}분 뒤 재수집 {tries}/{US_RETRY}", flush=True)
                    time.sleep(US_RETRY_WAIT * 60)
                    _tail_reset()
                    p2 = run_market(mk, uni)
                    if TAIL["behind"] < best[0]:
                        best = (TAIL["behind"], p2, _SERIES)
                behind, payload, best_series = best
                globals()["_SERIES"] = best_series
                payload["late_ratio"] = round(behind / max(1, TAIL["total"]), 3)   # schedule_gate.py 가 재수집 여부 판단
                payload["diag"] = list(payload["diag"]) + ([f"재수집 {tries}회(늦은 종목 50% 초과)"] if tries else []) \
                    + ([("보강경로점검: " + " / ".join(probe))[:700]] if probe else [])
            path = f"output/universe_{mk}.json"
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
            print(f"wrote {path} — {payload['count']:,} rows, {os.path.getsize(path):,} bytes")
            if _SERIES:
                sp = f"output/series_{mk}.json"
                with open(sp, "w", encoding="utf-8") as f:
                    json.dump(_SERIES, f, ensure_ascii=False, separators=(",", ":"))
                print(f"wrote {sp} — {_SERIES['count']:,} tickers, {os.path.getsize(sp):,} bytes")
        except Exception as e:
            traceback.print_exc()
            print(f"[{mk}] 실패 — 기존 파일 유지", file=sys.stderr)
            try:   # 실패 사유를 기존 산출물에 덧붙여 다음에 읽을 수 있게 한다
                path = f"output/universe_{mk}.json"
                if os.path.exists(path):
                    with open(path, encoding="utf-8") as f:
                        d = json.load(f)
                    d["last_error"] = (f"{datetime.now(KST).strftime('%Y-%m-%d %H:%M')} "
                                       f"{type(e).__name__}: {str(e)[:200]}")
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
            except Exception:
                pass


if __name__ == "__main__":
    main()
