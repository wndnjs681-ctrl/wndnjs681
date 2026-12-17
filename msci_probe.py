import json, sys
import screener_full as s
for bld, kw in [("dbms/MDC/STAT/standard/MDCSTAT01501", dict(mktId="STK", trdDd="20240430", share="1")),
                ("dbms/MDC/STAT/standard/MDCSTAT01901", dict(mktId="ALL", share="1"))]:
    try:
        js = s._krx_post(bld, **kw); r = s._krx_rows(js); print(bld, len(r), json.dumps(r[:2], ensure_ascii=False)[:600])
    except Exception as e:
        print(bld, "FAIL", e)
import FinanceDataReader as fdr
for c in ("005930", "034220", "000100"):
    try:
        d = fdr.DataReader(c, "2010-01-01", "2010-01-10"); print(c, d.head(2).to_dict())
    except Exception as e:
        print(c, "FAIL", e)
for src in ("KRX-DELISTING", "KRX-DESC"):
    try:
        d = fdr.StockListing(src); print(src, d.shape, list(d.columns)); print(d.head(3).to_string()[:500])
    except Exception as e:
        print(src, "FAIL", e)
