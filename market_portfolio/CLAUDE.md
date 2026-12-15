# market_portfolio — Claude Code 맥락

실적 반응 시뮬레이터 + 매크로 국면 대시보드. 게시: market.sielain.com (S0: Cloudflare Access 뒤, 본인만).
기준 문서는 `PLAN.md` 하나. **필요한 절만 지정해서 읽는다** (예: "PLAN.md §7.5만").

## 원칙 (PLAN.md §2, §12 요약)
- 숫자·통계·시뮬레이션은 전부 코드. LLM은 숫자를 만들지 않는다.
- 페이지 조회당 LLM 호출 0. 화면은 사전 계산 JSON을 읽기만 한다.
- 유료 API 호출 0. AI 해설은 로컬 Ollama만 (미리 생성 gemma3:12b, 질문 기본 qwen3:8b).
- 문구는 서술형("과거 강세 우위"). "사라·팔라·늘려라·줄여라·헤지하라", "반드시·확실히·보장" 금지.
- 모든 확률 옆에 표본 수·기간·기준일. 손실 쪽 숫자(90% 하단, CVaR)를 기대값과 같은 크기로.
- 개인정보(이름·이메일·아이디·비밀번호) 받지 않음.

## 구조
- `src/pf/` 패키지 (PYTHONPATH=src). 설정은 `pf.settings`, YAML 로드·검증은 `pf.config`.
- `app/main.py` Streamlit 진입점(`st.navigation`), 화면은 `app/views/`(I~VI + 관리 `admin.py`, 기본 화면 I — 기본 화면의 url_path는 항상 ""), 공통은 `app/common.py`.
- 화면 구성(12-03): 위 메뉴 탭(`st.navigation(position="top")`) (글자 28px) + 왼쪽 관심 그룹 칩(`common.topbar`, session key `group`) · 오른쪽 구성 종목 칩(누르면 `goto_ticker`로 V 이동, `last_ticker`도 미리 갱신), 아래 가운데 화면 : 오른쪽 종합 인사이트 패널 = 보이는 폭 7:3(`st.columns([2.2, 1])` — 간격 보정, 12-15 패널 1.5배, 사이드바 없음). 패널 `app/panel.py`(항상 표시, sticky). 규칙은 `pf.synth.rules`(F19). 패널은 화면보다 먼저 렌더.
- `config/coverage.yaml` 50종목(10그룹×5) + 테마. 테마 종목은 반드시 50종목 안.
- `config/glossary.yaml` ⓘ 가이드 단일 출처. `config/model.yaml` 시뮬·보정 관문·국면 경계(macro.market). `config/overview.yaml` I 시장 개요 패널 구성.
- `data/` 는 커밋 안 함 (Parquet·SQLite·게시 JSON).

## 개발
```
pip install -r requirements-dev.txt
pytest -q
PYTHONPATH=src streamlit run app/main.py      # PF_OFFLINE=1(기본) → 합성 데이터
```
- 모듈 하나씩 작성·테스트. 전체 재생성 금지. 데이터 파일을 직접 읽히지 말고 digest만.
- `PF_OFFLINE=1`에서 네트워크 없이 모든 화면이 떠야 한다.

## 문서
- `docs/user-guide.md` 사용 설명서, `docs/interactive-guide.html` 인터랙티브 가이드(단일 파일, 스크린샷 내장)
- 화면을 바꾸면: 스크린샷 다시 찍기(`docs/screenshots/`, 합성 데이터) → `python docs/build_interactive_guide.py`. 가이드의 계산 규칙(국면 점수·5일 확정·종합 판단)은 `pf.macro`·`pf.synth.rules`와 같게 유지

## 배포 (맥미니)
- 운영은 sielain.com 저장소(`/Users/sielain/docker`) compose의 `market-app` 서비스(`market_frontend`, 127.0.0.1:8502). `/docker/market-app` → 이 폴더 symlink.
- push만 하면 맥미니 auto-deploy(5분)가 `market_portfolio/` 변경 시 재빌드. 운영 기록은 sielain.com `log.md`·`docs/market-subdomain-deploy.md`.
- 이 폴더의 docker-compose.yml은 로컬 개발 전용(`market_dev`, 8503).
- 터널은 원격 관리형(토큰): 라우트는 Cloudflare 대시보드 Published application routes에서만. Ollama는 macOS 직접 설치, `host.docker.internal:11434`.

## 배치 명령
```
python -m pf.jobs.run daily                              # 매일 배치: 산업 그룹 10개 + 실적 1~5일 전 예측 기록
python -m pf.jobs.run publish --group semis [--cache]   # 그룹 실적 반응 계산 → data/publish/ticker/*.json
python -m pf.jobs.run show AVGO                          # 게시 결과 요약 (Claude에는 이것만 보여준다)
python -m pf.jobs.run earnings-eval [--show]            # 실적 반응 예측 검증 MC vs ML (walk-forward, Claude에는 이 출력만)
python -m pf.jobs.run record AVGO                        # 실적 전 예측 기록 → data/predictions/
python -m pf.jobs.run ai [--show semis]                  # AI 해설 미리 생성만 / 1건 확인 (근거·시도·템플릿 사유)
python -m pf.jobs.run briefing [--kind ai|stock] [--end YYYY-MM-DD]   # VI. 주간 동향 생성 (기본: 지난 7일, 두 종류)
python -m pf.jobs.run briefing-show [--kind ai] [--id N] # 저장된 리포트 요약 (Claude에는 이것만 보여준다)
python -m pf.jobs.run briefing-list | briefing-feeds | briefing-import <폴더> [--replace] [--dry-run]
python -m pf.jobs.run briefing-queue [--run]            # 관리 화면 '다시 생성' 대기열 보기 / 지금 처리
python -m pf.jobs.run briefing-backfill --from 2026-01-01 [--to ..] [--kind ai] [--dry-run] [--replace]   # 지난 주 보충 생성 (Google News 검색)
python -m pf.jobs.run briefing-audit --from 2026-11-01 [--to ..] [--kind ai] [--backfill] [--full]   # 리포트 품질 점검 (Claude에는 이 출력만)
python -m pf.jobs.run briefing-index [--rebuild]       # 지난 리포트 RAG 색인 (보통은 스케줄러가 1분마다)
python -m pf.jobs.run briefing-search "3월 MCP" [--kind ai] [-k 6]   # 검색 결과 확인
```
- 운영: `docker compose exec market-app python -m pf.jobs.run ...` (`/Users/sielain/docker`에서)
- 매일 07:15 KST `market-jobs` 컨테이너(`pf.jobs.scheduler`)가 `daily` 실행. 결과 `data/publish/status.json`
- 컨테이너 시작 시 오늘 배치가 없거나 `status.json`의 `code_hash`(src/pf + config 해시)가 현재와 다르면 즉시 1회 실행 → 새 기능 배포 직후에도 화면이 바로 채워짐
- 그룹·캘린더: `pf.events.reactions.event_paths`(CAR 경로) → `pf.publish.group`(data/publish/group/*.json, calendar.json). 종목 JSON을 읽으므로 publish_all에서 종목 계산 뒤 실행
- 밸류에이션: `pf.data.fundamentals`(Alpha Vantage 분기 재무, `ALPHAVANTAGE_API_KEY`, 하루 20회 대기열) → `pf.valuation`(TTM·분할 보정 — 직전·직후 분기 주식수로 이미 반영 여부 판단·그룹 합산·`insight` 해설 수치·`history_like` 과거 비슷한 백분위 이후 수익률(전체 기간 대비, 독립 구간)·선행 P/E 누적) → `pf.publish.valuation`(data/publish/valuation/*.json). 실패해도 다른 배치 결과는 유지
- AI 해설(F20 1단계): `pf.ai.digest`(게시 JSON → 근거 문장, 숫자는 여기서만) → `pf.ai.client`(Ollama `/api/chat`, 오프라인은 FakeLLM, `PF_AI_BACKEND=ollama|fake|off`) → `pf.ai.guard`(근거 대조·금지어·길이, 실패 시 1회 재시도) → `pf.ai.pregen`(매일 배치 끝, data/publish/ai/*.json, 실패·Ollama 없음은 템플릿). 확인: `python -m pf.jobs.run ai --show semis`. 프롬프트를 바꾸면 `PROMPT_VERSION`을 올린다
- 자유 질문(F20 2단계): `pf.ai.qa.answer` — 범위 밖 거절(LLM 미호출) → 화면 digest + 관련 용어 → qwen3:8b(기본, `ai.chat_model`) → guard(질문 속 숫자 허용) → 1회 재시도 → 근거 일부. 패널 `_qa_section`(`st.cache_resource`로 클라이언트·대기열 Gate 공유). 기록 data/ai/qa/*.jsonl, 한도는 model.yaml ai.*. 모델 선택 `ai.chat_models`(생각 모드 모델은 `pf.ai.client`가 think 끔), 비교 `python -m pf.jobs.run ai-bench --models a,b`(config/ai_questions.yaml). 질문 속 그룹·종목은 `qa.route`가 그 근거를 화면 근거 앞에 넣고, `answer_issues`가 근거 형식 복사·대상 미언급을 반려. 평균·순위·비교는 `pf.ai.compare`가 계산해 근거에 넣는다(모델이 계산하지 않음 — 새 비교 질문 유형도 여기에 추가)
- 매크로(v0.21 두 속도): `pf.data.fred`(FRED, 키 `FRED_API_KEY`, 없으면 공개 CSV `FredCsvClient`) + Yahoo(^VIX·^GSPC·^NDX·섹터 ETF) → `pf.macro.indicators`(매크로 층 6개 5일 확정 + 시장 층 4개 2일 확정, −10~+10, 경계 ±4, 급변 규칙 — 진입 즉시·해제 5거래일 히스테리시스, 진정 = 수준 또는 회복(VIX 진입 뒤 최고 절반·나스닥100 최저 +20%), 해제 뒤 새 충격만 재진입 v0.25) → `pf.macro.publish`(data/publish/macro.json, 2007년부터 계산) + `pf.macro.evaluate`(같은 계산으로 52주 고점 −15% 하락 구간의 탐지 지연·오경보, 6개 안·v0.21·v0.22·현재안 비교, 판별력(이후 63일 −10% 낙폭 확률) → macro_eval.json, `python -m pf.jobs.run macro-eval`). 확률로 보기(v0.26) `pf.macro.prob`(향후 21거래일 변동성 ≥ 20%·−5% 하락 확률, L2 로지스틱 λ=50·시장 연속값 6개, 2012~ walk-forward 검증·보정·같은 예측 구간 실제 비율 → macro.json `prob`; 63일 −10%는 검증에서 예측력 없어 제외). 회사채 참고 카드(v0.27) `pf.macro.bondcheck`(S&P 500 1990~·FRED DAAA, −10% 하락 직전 AAA 금리 1년 저점 대비 상승·고점 근처 날 백분위·상승 기준별 정밀도/재현율 → macro_eval.json `bond_check`, 서술만 — 신호 아님, DAAA는 S0 전용). 자산군 가이드(F17) `pf.macro.assets`(국면별 이후 63거래일 SPY·IEF·TLT·DBC·UUP·BIL, 연속 구간 = 표본 단위, 구간 부트스트랩 CI → macro.json `assets`). 신용(ICE) 값은 화면에 내지 않는다
- VI. 주간 동향(F22, v0.28 배치 · v0.29 화면 · v0.30 관리): `config/briefing.yaml`(피드·추적 키워드·산업·토 08:00) → `pf.briefing.collect`(RSS·Atom, urllib, 오프라인은 합성 기사) → `pf.briefing.analyze`(키워드 언급 기사 수·자동 추출·산업 분류·주간 등락·다음 주 실적 — 숫자는 여기서만) → `pf.briefing.generate`(번호 붙은 근거 → gemma3:12b JSON(`fmt="json"`) → 항목별 검증(인용 번호·`guard.check`·목록 밖 이름) → 1회 재시도 → 실패 항목만 템플릿, `PROMPT_VERSION`) → `pf.briefing.db`(SQLite `data/briefing/briefing.db`, 주차·종류당 1건, 다시 생성 = 교체, 삭제 = 표시 → 30일 뒤 완전 삭제, 저널 DELETE 모드 — 두 컨테이너 공유라 WAL 안 씀). 스케줄러가 매일 배치와 함께 돌리고 놓친 회차를 채움(`PF_WEEKLY=0`이면 끔). 과거 스킬 산출물 이관 `pf.briefing.importer`(원본은 data/briefing/imports/). **화면은 이 DB를 읽기 전용으로 읽는다**(게시 JSON 원칙의 예외). 화면 `app/views/briefing.py`(읽기는 `pf.briefing.view` — archive·report·latest·keyword_matrix·digest), I 카드는 `overview.py`의 '이번 주 동향'(`briefing_jump` → VI), 패널 자유 질문 근거는 `bf_report`(없으면 최신) 리포트의 `view.digest`. 관리 화면 `app/views/admin.py`만 DB에 씀(삭제 표시·복구·완전 삭제·업로드 이관 `importer.import_uploads`). 다시 생성은 화면에서 돌리지 않는다: `db.requests` 대기열 → 스케줄러가 `PF_QUEUE_POLL`(60초)마다 `scheduler.process_queue` → `generate.regenerate`(기존은 삭제 표시로 보관, 새 결과 기사 0건이면 기존 복구). 놓친 회차 채우기(`weekly_due`)는 삭제 표시 포함 '있음'으로 보고 빠진 종류만 만든다
- VI RAG(F22 5단계, v0.31): `pf.briefing.rag` — 리포트 → 청크 → 임베딩(Ollama bge-m3 `/api/embed`, 맥미니에서 `ollama pull bge-m3`; 오프라인·테스트는 HashEmbedder) → briefing.db `chunks`·`chunk_vecs`(스키마 3). 색인은 스케줄러 `queue()`가 `index_pending`. 검색 `rag.search`(낱말 IDF + 회사 이름→종목 코드 + 키워드 별칭 + 코사인 정규화 합, 달 조건·최근 6주 창, NumPy 전수 — sqlite-vec 안 씀). VI `지난 리포트에서 찾기`, 패널 질문은 `qa.search_extra`(근거 맨 뒤 'search' Digest). 청크 규칙을 바꾸면 배포 뒤 `briefing-index --rebuild`
- 지난 주 보충 생성(v0.32): `pf.briefing.backfill` — RSS는 최근 1~2주만 주므로 지난 주는 Google News RSS 검색(`after:`·`before:`, 질의는 briefing.yaml `backfill.queries`, 요청 간 1.5초)을 피드로 넣어 `generate.generate`와 같은 길로 만든다. `meta.backfill`(관리 화면 출처 '보충'), 있는 주(삭제 표시·이관 포함)는 건너뜀(`--replace`면 regenerate), 기사 0건은 저장 안 함. `collect.parse_feed`는 `<source>`가 있으면 그 출처명·제목 끝 ' - 출처' 제거. 운영 실행은 `market-jobs` 컨테이너에서(Ollama·DB 공유)
- I. 시장 개요: `config/overview.yaml` → `pf.publish.overview`(data/publish/overview.json). market_monitor 패널 4개(지수·원자재·국채·섹터)를 옮긴 것. 수치만, 판정은 II
- 모델: `pf.events.reactions`(반응일·β 조정 초과수익) → `pf.sim.mixture`(3성분 t 혼합 MAP-EM, 그룹 축소) → `pf.sim.reaction_mc`(40만 회)

## MVP 순서 (PLAN.md §13)
골격 → V. 종목 반응 분포(AVGO, 12/09 실적 전) → II. 매크로 국면 → III·IV 그룹 — 모두 구현됨(11-26). I. 시장 개요·두 속도 국면 점수(11-27). F20 2단계 자유 질문(11-28). F17 자산군 가이드(11-29). 다음은 3단계 골든 세트 평가, v1(F8·F9·F21).
