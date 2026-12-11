# 아침 급등주 보고 — 실행 방법 (예약 작업이 매일 이 파일을 읽고 따른다)

비용을 아끼는 것이 우선이다. 웹 검색·브라우저·하위 에이전트를 쓰지 않고, 도구 호출은 아래 순서대로 최소로 한다. 지난 날 보고는 참고하지 않는다. 사용자에게 묻지 않는다. 한국어.

0. 먼저 ToolSearch 로 "select:mcp__claude-code-remote__add_repo" 를 불러온 뒤(처음엔 이름만 보이고 바로 호출할 수 없는 지연 도구다), mcp__claude-code-remote__add_repo 를 owner "wndnjs681-ctrl", repo "wndnjs681", access "push" 로 한 번 호출한다(텔레그램·GitHub 실행 요청에 필요한 권한). 클론은 하지 않는다. 실패해도 계속 진행한다.

1. 한 번의 Bash 로 준비한다(작업 폴더는 매번 새로):
   ```
   D=$(mktemp -d) && cd $D && B=https://raw.githubusercontent.com/wndnjs681-ctrl/wndnjs681/main && \
   curl -sL "$B/output/movers.json?t=$(date +%s)" -o movers.json && curl -sL "$B/movers_report.py?t=$(date +%s)" -o movers_report.py && \
   python3 -I movers_report.py prep && pwd
   ```
   - 첫 줄에 "⚠ 오늘 자료 아님"이 보이면 GitHub 예약 실행이 밀린 것이다. `gh api -X POST repos/wndnjs681-ctrl/wndnjs681/actions/workflows/movers.yml/dispatches -f ref=main` 로 실행시키고, Bash run_in_background 로 `until curl -sL "$B/output/movers.json?t=$(date +%s)" | grep -q "\"asof\": \"$(TZ=Asia/Seoul date +%F)"; do sleep 30; done` 를 최대 20분 기다린 뒤 1번을 다시 한다. 그래도 아니면 그대로 진행한다(보고에 자동으로 경고가 붙는다).

2. 출력만 보고 같은 폴더에 R.json 을 Write 로 쓴다(한 번에). 형식:
   `{"kr":{"<[ ] 안의 코드>":{"why":"","th":[""],"flag":"","weak":false}}, "us":{"<티커>":{"n":"기업명","why":"","th":[""],"flag":"","weak":false}}, "sum":["국내 한 문장","미국 한 문장"], "warn":["주의 한 문장", "..."]}`
   - why: 그 종목의 공시·뉴스 줄만 근거로 1~2문장(짧게, 60자 안팎). 공시가 있으면 공시 우선. 미국 영문 헤드라인은 한국어로 요약.
   - 헤드라인이 "급등… 이유는?", "무슨 회사길래", 시세·수급·'내일장 고래 종목' 같은 기사뿐이면 추측하지 말고 why 를 "뚜렷한 재료 기사 없음(수급·테마 추정)"으로, weak 는 true.
   - n(미국 기업명): 괄호 앞 짧은 이름을 쓰되 18자 이하로, 어색한 약어는 고친다(예: "Monte Rosa Tx" → "Monte Rosa", "Viking Tx" → "Viking Thera.", "Frequency Electronics" → "Frequency Elec."). 한국에서 흔히 쓰는 한글 이름이 있는 회사는 한글(엔비디아, 테슬라, 루시드 등). 티커는 쓰지 않는다.
   - th: 테마 1~2개(예: 로봇, 바이오, 비트코인, 보안, M&A, 실적). flag: 유상증자·공모·루머·비구속 계약 같은 주의 한 단어(없으면 "").
   - sum: 국내·미국 각각 공통 테마 한 문장. warn: 악재성 공시·루머·거래대금 작은 종목 등 2~4개.

3. `cd <1번 폴더> && python3 -I movers_report.py build R.json` — 보고(report.md)·텔레그램 글·대시보드 문서(doc.json)를 만들고 텔레그램 전송까지 요청한다. 일정(이번 주·다음 주)은 스크립트가 넣는다.
   - "텔레그램 전송 요청 실패"가 나오면 0번(add_repo)을 아직 안 했거나 실패한 것이다. 0번을 한 번 더 한 뒤 `python3 -I movers_report.py send` 로 한 번만 재전송한다.

4. 대시보드 급등주 탭: ToolSearch 로 ArtifactData 를 불러와 action "set", url "https://claude.ai/artifact/JbNUTpg2KDaB5BW3PxP9vg", collection "movers", doc_id 오늘 날짜(YYYY-MM-DD), file_path <1번 폴더>/doc.json. 이미 있다고 거부되면 get 으로 version 을 보고 if_version 을 붙여 한 번 더. 페이지(HTML)는 건드리지 않는다.

5. 최종 답변 = 3번 출력의 보고 본문(report.md 내용) 그대로 + 마지막 두 줄(텔레그램 전송 결과, 대시보드 저장 결과). 저장소에 커밋하지 않는다.
