# '코덱스로 할까?' 예 = 그 지시 하나만 코덱스 세션 — 설계 (2026-12-21, S1)

형 결정(12-21): '예' = **그 지시 하나만** 코덱스. 방은 클로드 방(kind 그대로), 그 지시 하나를 코덱스 세션이 맡는다. 원칙: 엔진 모듈은 입출력만, 판단은 공통 한 벌. 새 엔진 분기(`is_codex` 류)를 판단 모듈 밖에 박지 않는다.
배경: `2026-12-20-session-routing-notes.md` B3 절, `2026-12-18-session-per-task-spec.md`. 지금 '예'는 `marina_discord_ask._route_answer` 가 room-events 에 기록만 한다.

## 0. 핵심 아이디어 — 새 길을 안 만들고 `engine` 필드 하나로 갈아 끼운다
- `marina_engine.engine_name(rec)` 은 이미 `rec["engine"]` 을 `kind` 보다 먼저 읽는다(헤드 스왑용으로 둔 칸, 지금은 아무도 안 쓴다). 방 기록에 `engine: "codex"` 를 적으면 `engine_of(rec)` 를 쓰는 55곳(띄우기·말 넣기·훅 대상·상태·기록 읽기)이 **코덱스 어댑터로 그대로 돈다** — 코덱스 방 코드 재사용, 새 분기 0.
- 그 지시의 코덱스 세션은 **같은 방(tmux 이름·작업 폴더·채널·상태 폴더)** 에서 뜬다. 코덱스 답은 방 MCP `reply`(`marina_discord_tools`, 방 `.env` 토큰·`access.json` 채널 문지기)라 같은 채널로 간다. 띄우기는 기존 `marina_room_life.cmd_start` → `engine_of(s).launch` 한 길.
- 새 모듈 `marina_route_codex.py` 하나가 **판단·순서**를 갖는다(바꾸기·되돌리기). 엔진 모듈(codex·claude)은 안 고친다.

## 1. '예'를 누르면 클로드 세션은? 지시 원문은 어디서?
- **클로드 세션은 멈춘다(tmux_stop)** — 같은 작업 폴더에서 둘이 나란히 못 돈다. 대화 기록 jsonl 은 그대로 두고 `pastSessions` 에 더한다(renew 와 같다).
- **원문은 버튼이 뜰 때 적어 둔다.** 버튼 호출부 두 곳이 이미 그 글을 들고 있다 — `_renew_locked` 의 `text`(= 인계 + `wake_prompt(msgs)`, 클로드 첫 지시와 같은 것)·`cmd_new` 의 `first`. `route_ask(sd, ch, ref, first=…)` 로 받아 게시 성공 뒤 `route-ask-first.txt`(방 상태 폴더, 0600)에 쓰고, `route-ask.json` 에는 `sid`(그때의 클로드 대화 ID)·`ts`(게시 시각)만 더한다(카드 json 을 키우지 않는다). 코덱스 첫 지시 = 이 원문 + 한 줄 머리말 `[마리나] 클로드 계정이 한도라 이 지시만 코덱스가 맡는다. 앞 클로드 세션이 일부 했을 수 있다 — git status·diff 로 확인하고 이어서 해`.
- 판단 한 벌: 아래 3단계 "아직 유효한가"를 통과해야만 넘긴다.

## 2. 코덱스 세션을 어떻게 띄우나 / 표식
`swap_to_codex(ref)` (방 잠금 `room_lock` 안, 떼어 낸 프로세스에서):
1. 유효성: `route-ask-first.txt` 있음 · `route-ask.json.sid == _live_sid(rec)`(그 사이 다른 세션으로 안 갈아탐) · 그 지시의 턴이 안 끝남(`stopped-at <= ts`) · 방이 이미 코덱스 전환이 아님. 하나라도 어긋나면 안 넘기고 채널에 한 줄("그 지시는 이미 끝났어/다른 지시가 왔어 — 그대로 둘게").
2. 코덱스 사용량 확인(§4) → 막혔으면 안 넘긴다.
3. 표식 쓰기: 상태 폴더 `codex-task.json` = `{at, mid(지시 글 id), back:{sessionId, forkedFrom}}`(되돌릴 클로드 값). 방 기록에 `engine:"codex"`, `codexAccount`(없으면 `marina_codex.DEFAULT_ACCOUNT`). **표식 두 곳의 역할**: `rec.engine` = 어댑터를 고르는 값(진실), `codex-task.json` = 되돌릴 값과 시각(`rec.engine=="codex"` 인데 kind 가 codex 가 아니고 파일이 없으면 자가 치유로 클로드 복귀).
4. `tmux_stop` → `cmd_start(first=머리말+원문)` (codex 의 `sessionId`·`rollout` 은 코덱스 SessionStart 훅이 방 기록에 채운다. 클로드 값은 3번에서 이미 파일에 있다).
5. 뜨면 room-events `{"type":"route-codex","from","mid","old"(클로드 sid),"account"}` + 채널에 한 줄("코덱스로 넘겼어 — 이 지시만"). 카드 PATCH 는 답함 상태로.
- **허브 함정**: `HAS_OWN_HUB` 소비자(`marina_discord_rest.py` 포럼 위치·`marina_forum.py:533`·`marina_room_tools.py:605`)가 `engine_of(rec)` 로 코덱스 허브(chat-bot 카테고리)를 고르면 이 방의 진행 글이 엉뚱한 포럼에 생긴다. `marina_engine.hub_engine(rec)`(= `engine` 필드를 뺀 기록의 엔진) 한 개를 두고 그 3곳만 이걸 쓴다. 대시보드 `codex` 플래그(`marina_board.py:143`)는 그대로 둔다(지금 코덱스로 도는 걸 보이는 게 맞다).

## 3. 끝나면 어떻게 클로드로 돌아가나 (renew 흐름 어디)
- 되돌리는 시점 = **다음 새 지시** — 판정은 새로 만들지 않고 `marina_discord_renew._decide`(= `starts_new_session` 규칙 표) 그대로. 코덱스 전환 방은 `engine_of(rec).HAS_CHANNEL_PLUGIN` 이 거짓이라 규칙 표 맨 위 게이트에서 "클로드 개발 방이 아님"으로 막히니, 판정에 넘기는 기록만 `claude_view(rec)`(= `engine` 필드를 뺀 사본)로 바꿔 부른다. 일하는 중 글·답장·진행 글은 "같은 세션" 이유가 나와 코덱스가 계속 받는다.
- 끼우는 곳 한 군데: `marina_discord_wake.wake()` 의 `tmux_alive` 가르기 **앞**. `codex-task.json` 이 있고 `message` 가 있으면 `end_if_new(rec, channel, message, thread)` 를 부른다 — 새 지시면 방 잠금 안에서 `tmux_stop`(코덱스) → 방 기록 `engine` 지우고 `sessionId`·`forkedFrom` 를 `back` 으로, `rollout` 지움 → 표식 파일 삭제 → room-events `route-codex-end` → **그대로 아래로 흘려** 기존 경로가 처리한다(tmux 가 죽었으니 `_wake_locked` → `_decide` → `_renew_locked(route=True)` = 인계 달린 새 클로드 세션, 계정은 그때 규칙으로 다시 고른다). 쉬던(2시간 내림) 코덱스 방도 같은 길이다.
- 판정에 못 읽음·예외가 나면 되돌리지 않는다(회귀 0 — 코덱스가 받는다). 표식이 24시간 넘게 남으면 낡은 것으로 보고 다음 글에서 되돌린다.

## 4. 코덱스가 막혔거나 기동 실패
- 사용량: `marina_codex.live_rate_limits(account)`(5분 캐시, 2~5초)의 primary·secondary 중 `used_percent >= ROUTE_BUSY_PCT(90)` 이면 **안 넘긴다** — 채널에 "코덱스도 90% 넘어서 그대로 클로드로 계속할게", 카드는 답함 정리. 조회 실패(None)는 막힌 게 아니니 일단 시도(정해야 할 것 2).
- 기동 실패(`cmd_start` 실패·tmux 안 뜸·`boot_check` 막는 화면): `engine`·표식을 지우고 `back` 값으로 되돌린 뒤, **옛 클로드 대화를 resume** 해 한 줄("코덱스를 못 띄워 이어서 해 줘 — 하던 지시를 계속")로 받게 한다(원문은 그 대화에 이미 있다 — 다시 넣지 않는다). 채널에 "코덱스를 못 띄워 클로드로 이어서 받았어"(`renew` 의 `RENEW_FAIL_NOTICE` 방식, 원인은 로그만). 클로드도 못 뜨면 `RENEW_LOST_NOTICE`.
- 코덱스 세션이 돌다 한도 오류로 끊기는 경우는 지금 코덱스 방의 `last_turn_error` 길이 그대로다(이번 조각 밖).

## 5. 기다릴게·두 번 누름·낡은 카드
- **wait**: 지금처럼 기록만(`route-ask` answer=wait) + 카드 정리. `route-ask-until` 이 다시 묻는 시각을 막고 있다. 바뀐 것 없음.
- **두 번 누름**: `_route_answer` 가 `route-ask.json` 을 `route-ask.json.claim` 으로 **rename**(원자적)해 이긴 쪽만 진행, 진 쪽은 "이미 처리했어". swap 은 방 잠금 안이고 `codex-task.json` 이 있으면 시작하지 않는다.
- **낡은 카드**: ① 메시지 id 불일치(기존) → "지난 질문이야" ② 지시가 이미 끝남·다른 세션으로 갈아탐(`sid`·`stopped-at` 비교) → 안 넘기고 한 줄 ③ 이미 코덱스 전환 중 → "이미 코덱스가 하는 중". 버튼 답은 3초 안에 돌려줘야 하니 `answer` 는 "코덱스로 넘기는 중…"을 바로 돌려주고, 넘기기는 `marina session route-codex <ref>`(떼어 낸 프로세스, `renew` 서브명령과 같은 모양)가 한다.

## 6. 바꿀 파일 · 시험 · 조각
| 파일 | 지금 줄 | 증가 | 비고 |
|---|---|---|---|
| `plugin-discord/scripts/marina_route_codex.py` (새) | — | ~230 | `swap_to_codex`·`end_if_new`·`claude_view`·상수. 800줄 한참 아래 |
| `marina_discord_ask.py` | 483 | +30 | route_ask(first)·`_route_answer` 의 claim·유효성·스폰 |
| `marina_discord_renew.py` | 429 | +3 | route_ask 에 text 전달 · `claude_view` 는 새 모듈 것을 씀 |
| `marina_room_new.py` | 722 | +2 | route_ask 에 first 전달 |
| `marina_discord_wake.py` | 689 | +14 | `wake()` 앞 훅 한 줄 + `cli_route_codex`. 703 — 800 안 |
| `marina_session.py` | 571 | +4 | `route-codex` 서브명령 등록(`renew` 옆) |
| `marina_engine.py` | 63 | +8 | `hub_engine` |
| `marina_discord_rest.py`·`marina_forum.py`·`marina_room_tools.py` | 326·604·684 | +1씩 | hub 3곳 |
- 800줄 위험 없음(최대 `wake.py` ~703). 넘기 시작하면 `cli_route_codex` 를 새 모듈로.
- **시험**(새 시험 파일 금지, 상한 꽉 참): `plugin/tests/test-session-renew.sh` 끝에 14번대 블록(`lib/harness.sh` 격리, `fake_codex.py`·가짜 tmux·`fake_discord`). 확인: ① route_ask 가 원문·sid·ts 를 적음 ② '예' → swap: `engine` 코덱스, 표식 파일 `back` 값, tmux 새 이름 같음, 코덱스 argv 에 머리말+원문, 클로드 tmux_stop ③ 사용량 ≥90 → 안 넘김·클로드 그대로 ④ 기동 실패 → 클로드 resume·표식 없음 ⑤ 두 번 누름 → 한 번만 ⑥ 지시가 이미 끝남 → 안 넘김 ⑦ 코덱스 전환 방에 새 지시 → 클로드로 복귀 후 `_renew_locked`(route) / 답장·일하는 중 글 → 코덱스가 받음 ⑧ `hub_engine` 은 전환 중에도 클로드 허브. 마지막에 `test-engine-contract.sh`·`test-codex-deliver.sh`·`test-session-renew.sh`·`test-py39-compat.sh`. 돈·보안 아님 — 위 중 ⑤(중복 swap)만 회귀 필수, 나머지는 한 동작에 한 시험.
- **조각**(각각 developer 한 번, 100턴 안):
  - **R1a** — ask.py·renew.py·room_new.py: route_ask 가 원문·sid·ts 적기 + `_route_answer` claim·유효성 + 스폰 자리(스폰 대상은 R1b 의 서브명령, 시험은 스폰 호출 인자까지). 시험 ①⑤⑥.
  - **R1b** — `marina_route_codex.swap_to_codex`·사용량 확인·실패 되돌림·`route-codex` 서브명령·`hub_engine`+3곳. 시험 ②③④⑧.
  - **R1c** — `end_if_new`·`claude_view`·`wake()` 연결·낡은 표식·자가 치유. 시험 ⑦. (R1b 뒤)
- 실제 확인(R1 뒤 qa, 맥미니 시험 방, 코덱스 계정 b 로그인 필요): 카드 '예' → 같은 채널에 코덱스 답 / 진행 글이 이 방 포럼에 생김 / 다음 새 글 → 클로드 새 세션. 이번 설계에선 **코드·실제 둘 다 안 봤다**(읽기만).

## 7. 가정·못 본 것
- 가정: 코덱스 훅(`hook-codex-start`·`hook-stop`)이 `stopped-at`·`turn-at` 을 클로드와 같은 파일에 쓴다(`marina_hooks_stop.py:88` 은 엔진 공통으로 읽었으나 코덱스 Stop 훅 경로는 안 따라가 봄) — R1c 에서 확인, 안 쓰면 `_busy_reason` 이 턴을 못 봐 "쉬는 방"으로 오판한다.
- 가정: bot 이 클로드 방에 글이 와도 `wake()` 를 부른다(`wake()` 가 `tmux_alive` 일 때 `deliver_missed` 로 "alive" 를 돌려주는 구조로 추정, `bot.ts` 는 안 읽음) — R1c 에서 확인.
- `marina_codex.rate_windows` 는 `kind==codex` 방만 센다 — 전환 중 방의 rollout 은 코덱스 사용량 표에서 빠진다(표시만, 판단엔 `live_rate_limits` 를 씀).

## 정해야 할 것
1. **'예' 때 클로드 세션**
   - (a) 바로 멈춘다 (추천) — 같은 폴더에 둘이 못 돌고, 한도 90%대에서 어차피 곧 끊긴다. 되돌리기 쉬움: 클로드 대화가 jsonl 로 남아 resume 가능.
   - (b) 돌던 턴이 끝날 때까지 기다렸다 넘긴다 — 일은 안 잘리지만 한도가 이미 찬 상태라 오래 걸릴 수 있다. 되돌리기 쉬움.
   - (c) 그대로 두고 코덱스도 띄운다 — 같은 파일을 둘이 건드린다. 비추천.
2. **코덱스 사용량을 못 읽을 때(조회 실패·로그인 만료)**
   - (a) 일단 넘겨 본다, 실패하면 클로드로 복귀 (추천) — 버튼을 눌렀다는 건 형이 넘기길 원한 것이고 복귀 길이 있다. 되돌리기 쉬움.
   - (b) 못 읽으면 안 넘긴다 — 안전하지만 버튼이 아무 말 없이 무력해진다. 되돌리기 쉬움.
3. **코덱스가 끝나고 클로드로 돌아오는 때**
   - (a) 다음 새 지시가 올 때, 규칙 표 그대로 (추천) — 이어 말하기·답장은 코덱스가 받아 맥락이 안 끊기고 규칙이 한 벌이다. 되돌리기 쉬움.
   - (b) 코덱스 턴이 끝나자마자 — 끝 보고 뒤 이어 말하기가 새 클로드 세션(인계 요약 없이 원문)으로 간다. 되돌리기 보통(Stop 훅 연결 필요).
   - (c) 시간 제한(예: 2시간) 뒤 — 규칙이 둘이 되고 제한값을 또 정해야 한다.
4. **전환 중 방의 진행 글(포럼) 위치**
   - (a) 원래 프로젝트 포럼에 그대로 (추천) — 방은 클로드 방으로 남기로 했으니 화면이 안 갈라진다. `hub_engine` 필요. 되돌리기 쉬움.
   - (b) 코덱스 허브 포럼 — 코드는 줄지만 한 방 글이 두 포럼에 갈라진다. 되돌리기 보통.
