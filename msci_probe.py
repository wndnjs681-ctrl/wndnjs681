import json, requests
r = requests.get("https://api.github.com/repos/FinanceData/marcap/contents/data", timeout=30)
print("marcap", r.status_code, [(x["name"], x["size"]) for x in r.json()][-6:] if r.ok else r.text[:200])
r = requests.get("https://api.github.com/repos/FinanceData/marcap", timeout=30); j = r.json(); print(j.get("pushed_at"), j.get("default_branch"))
import FinanceDataReader as fdr
for c in ("005930", "NAVER:005930", "YAHOO:005930.KS", "091990", "008560"):
    try:
        d = fdr.DataReader(c, "2010-01-01", "2026-12-01"); print(c, len(d), d.index[:1].tolist(), d.index[-1:].tolist(), d.iloc[0].to_dict())
    except Exception as e:
        print(c, "FAIL", type(e).__name__, str(e)[:100])
