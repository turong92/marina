# M1 인계 메모 — marina_mobile 보관 (멈춤: 코드 안 고침)

멈춘 이유: 분류 결과가 지시서의 "돌아와라" 조건 둘에 다 걸린다. 파일은 하나도 안 바꿨다.

## 분류 (plugin/ 아래 `marina_mobile` 사용처)
- (가) 모바일 화면 전용 시험(이름에 mobile + test-chain-mobile-ui): 22개
- (나) 다른 것을 시험하며 marina_mobile 을 import 하는 시험: 50개 (test-agent-*, answer-*, room-*, question-*, done-*, session-*, cli-*, queue-steering 등) — 25개 한도 초과
- (다) 운영 코드 2곳 + 문자열만(주석) 3곳
  - marina_chain_runtime.py:35 `_deliver_agent_input` — 체인 실행이 에이전트에 입력을 넣는 길. 살아 있다.
  - marina_handler.py:56 모바일 함수 28개 import(라우트용, 모바일 전용), 그러나 :3337 `mobile_outbox_drain`·`mobile_settings_drain`(보류함 드레이너 루프)와 :3412 `mobile_watch_state`(events 스냅샷 → events-poke·SSE·푸시)는 대시보드가 지금 돌리는 기능이다.
  - 주석뿐: marina_state.py:37, marina-web/chat-render.js:461, plugin-discord/scripts/marina_discord_ask.py:6(범위 밖)
- handler 안 `mobile` 낱말은 179줄.

## 걸린 조건
1. (나) 50개 > 25.
2. 살아 있는 기능이 모바일 본문에 기대: `_deliver_agent_input`(:1804), `mobile_outbox_drain`(:1618), `mobile_settings_drain`(:1594), `mobile_watch_state`(:955). 보관하려면 이 함수들과 딸린 헬퍼를 다른 모듈로 옮겨야 한다(= 설계 7절 "살릴 것" 옮기기와 겹침, 지시서가 범위 밖으로 둔 일).

## 선택지
- A (추천): M1 을 둘로. M1a = 살릴 함수 4개(+의존 헬퍼)를 새 모듈(예 marina_agent_io.py)로 옮기고 handler·chain_runtime import 를 바꾼다 — 동작 변화 0, 시험 영향은 `from marina_mobile import` 하던 (나) 50개가 새 모듈을 보게 바꾸는 기계적 치환. M1b = 남은 marina_mobile 을 attic 으로, (가) 22개 동반 이동, 모바일 라우트 걷어 냄. 이러면 (나) 치환은 sed 로 되는 수준.
- B: 살릴 함수를 옮기지 않고 attic 으로 가지 않는다 — marina_mobile.py 를 그 자리에 두고 `/mobile` 라우트와 (가) 시험만 끈다(파일 삭제 없음). 가장 싸지만 8,923줄이 그대로라 "보관"이 아니라 "비활성"이다.
- C: (나) 50개를 시험 방치하고 attic 으로 옮긴 뒤 attic 을 sys.path 에 넣는 shim — 비추천(보관의 뜻이 사라지고 import 경로가 숨는다).

## 확인 못 한 것
- (나) 50개 각각이 곁다리 import 인지 모바일 본문을 실제로 시험하는지는 grep 개수만 봤다(예: test-room-order·test-room-screen 은 marina_mobile.py 소스를 읽어 JS 조각을 실행 — 이런 건 (가)에 가까워 attic 이동 대상일 수 있음). A 를 고르면 이 50개를 개별 분류하는 일이 먼저다.
- 시험 상한 budget.json 은 `plugin-shell: 450` 하나. 아직 안 건드림.

## 추가 (A 승인 후 착수 전 재조사 — 다시 멈춤, 코드 안 고침)
- marina_mobile.py 8,923줄 중 `_MOBILE_HTML`(2794줄~끝, `/mobile` 화면)만 모바일 전용. 앞 2,790줄(mobile_state·send·answer·launch·settings·pins 등)은 **웹 대시보드가 같은 라우트 본문으로 쓴다**: handler.py:348-358 `/api/agent/<op>` → `/mobile/api/<op>` 별칭, marina-web/app-11-chat.js(`/api/agent/usage·launch·transcript-image·session-file·file` 등).
- 그래서 지시서의 "handler 의 모바일 라우트 걷어 냄 + marina_mobile 통째 attic" 은 `/mobile` 화면뿐 아니라 **웹 대시보드의 채팅 패널 백엔드까지 죽인다**(= "그 밖의 동작 변화 0" 위반). dashboard.log 실측으로는 `/api/agent/` 호출 0번, `/mobile` 5번, events-poke 17,627번이라 실사용은 없지만 코드 상 살아 있는 경로다.
- 옮겨야 하는 함수 닫힘(4개 + 의존)도 mobile_send(108줄)·settings 저장소·PTY 배달 등 약 910줄 — outbox_drain 이 mobile_send 를 부르고 mobile_send 가 mobile_answer 에서도 쓰이기 때문.
- 시험: 72개 중 46개는 `render_mobile_html`/HTML 속 JS 를 시험(= 화면 → attic), 나머지가 mobile_* 파이썬 함수를 `import marina_mobile as mm` 로 패치해 시험(함수가 옮겨지면 패치 대상 모듈 이름을 바꿔야 함).

## 결과 (옵션 1 로 진행, 2026-12-20)
- 한 일: `_MOBILE_HTML`·`render_mobile_html` → `plugin/attic/marina_mobile_html.py`(6134줄, 원본 verbatim; 되살리기는 README). `marina_mobile.py` 는 2787줄(백엔드만). handler 의 `/mobile` 화면 라우트·import 1개 제거. `/mobile/api/*`·`/api/agent/*`·events-poke·sw/manifest 는 그대로.
- 시험: HTML 의존 55개(지시서는 46개) → 순수 화면 23개 `plugin/attic/tests` 로 git mv, 혼합 32개는 HTML 구간만 잘라 `plugin/tests` 에 남김(파이썬 동작 검사는 유지). 상한 450 → 427.
- 곁다리 수정 2건: `marina-entrypoint.sh` 의 `mobile doctor` 가 `/mobile` 을 찔러 404 가 되므로 `/mobile/api/state` 의 200/403 으로 판정; `test-chain-render.sh` 가 옮긴 test-mobile-css-tokens 를 부르던 줄 삭제.
- run-affected: `PASS=179 FAIL=20 (선택 199개)`. 20개 = 기존 깨진 12 + chain-render(고침) + 병렬 부하 플레이키 6(codex-archive-newpanel·codex-board·codex-deliver·codex-status·discord-ask·discord-login-env, 단독 통과) + HEAD 에서도 깨진 3(session-mcp-hop·project-token·status-hook).
- 조심: 되살릴 땐 attic 시험도 `cat` 으로 합친 뒤 다시 plugin/tests 로. chat-render.js:10 주석이 옮긴 test-chat-render-shared.sh 를 언급(주석이라 둠).
