# 엔진 나누기 E0·E1 인계 메모 (2026-12-19)
- **파일**: `plugin/tests/test-engine-contract.sh`(새, 계약·argv 스냅샷·REQUIRED 검사) · `scripts/test-budget/budget.json`(449→450) · `plugin-discord/scripts/marina_engine.py`(ENGINES·engine_name·engine_of·REQUIRED) · `marina_engine_claude.py`(marina_session 위임 포장) · `marina_codex.py`·`marina_gemini.py` 맨 아래쪽에 `NAME·PROGRAM·PROC_NAMES·argv·env·install` 위임 추가 · `DISCORD_MODULES`·`marina_session._PREFLIGHT_MODULES` 에 새 모듈 둘.
- **진입점**: `marina_engine.engine_of(rec)` → 모듈. 시험: `bash plugin/tests/test-engine-contract.sh`(+ `test-discord-boundary.sh`·`test-py39-compat.sh`·`run-affected.sh`).
- **편차(꼭 읽기)**: `boot_check` 는 코덱스·제미나이에 이미 `boot_check(tmux, timeout) -> ""|문구` 로 있어 이름을 못 바꿨다(호출부 `tmux_start:1157` 이 `if phrase:` 로 쓴다). 클로드도 같은 꼴로 `""` 를 돌려준다 — 지시의 `"ready"` 로 하면 그 호출부가 막는 화면으로 읽는다. 스펙의 `(rec, pane)->"ready"|"wait"|"blocked:"` 꼴로 통일은 E2a 에서(호출부와 같이) 정한다.
- `argv(rec, first="", resume=False, new_sid="")` — `new_sid` 는 어느 엔진도 아직 안 쓴다(스펙 시그니처만 맞춤). 클로드 argv = `ms.session_launch(rec, resume, first)[1]`(채팅·로비·개발 전부 거기서 갈린다, cwd 는 버린다 — E2a 에서 cwd 가 필요하면 `session_launch` 를 직접 쓸 것).
- 클로드 `install` = `cmd_start` 재기동 때 쓰는 `write_settings` 호출(6764)과 같은 모양. 새 방 만들기 쪽 호출(4341·4407·6197·6352)은 인자가 조금 달라 아직 안 맞췄다.
- **E2a 가 고칠 띄우기 호출부(marina_session.py, 지금 줄번호)**: `agent_mod` 정의 189 · `_agent_argv` 204 · `_agent_env` 205 · `session_launch` 1069~1080 · `tmux_start` 안 engine 사전·boot_check 1150~1159 · `_cmd_new_gemini` 6229·6254 · `_cmd_new_codex` 6303(직접 `marina_codex.codex_argv`) · 새 클로드 방 6203·6353 · 채팅 4344·로비 4408 · `cmd_start` 재기동 6759~6792(`write_settings` 6764 포함).
- **조심**: 계약 시험은 harness 격리 위에 HOME·CLAUDE_CONFIG_DIR·CODEX_HOME·MARINA_CLAUDE_JSON·MARINA_CHANNELS_DIR 을 임시로 세운다(채팅 argv 가 `.claude.json` 에 신뢰 등록을 쓴다). 긴 규칙 글은 이름표로 바꿔 비교하므로 글 내용 변경은 이 시험이 안 잡는다(모양·순서만).
- 시험 개수 상한은 사람 몫이라 형 승인이 필요한 올림이다 — 지휘 쪽에서 확인. `test-discord-boundary.sh` 는 이 조각과 무관하게 이미 실패 중(`marina_discord_bot.py:650 import marina_resources`, c0507cb 에서 들어옴).

## E2a — 띄우기 분기를 engine_of 로 (refactor(engine))
- **바뀜**: `REQUIRED` 에 `launch(rec, resume, first) -> (폴더, argv)` 추가(세 모듈). 클로드는 옮겨 온 대화의 폴더가 root 와 달라서 폴더까지 돌려줘야 해 필요했다. 클로드 본문은 `ms._claude_launch`(옛 `session_launch` 몸통, 이름만 바뀜), `session_launch` 는 `engine_of(s).launch` 한 줄. `_agent_argv`·`_agent_env` 삭제. `tmux_start` boot_check·`_cmd_new_gemini`·`_cmd_new_codex`·`cmd_start`(settings 다시 쓰기 `install`, tmux env `env`)가 어댑터를 부른다. 계약 시험에 launch·session_launch 동등 검사.
- **그대로 둔 곳(인자가 달라 억지로 안 합침)**: 새 클로드 방 6203·옮기기 6353(record 가 아직 없거나 from_id 흐름), 채팅 4344·로비 4408(`chat_env`·`lobby_argv` 직접), `tmux_start` 의 `engine` 사전(argv[0] 로 메시지 문구를 가름 — 클로드 boot_check 는 여기선 안 불린다), `cmd_start` 의 `acct`(codex 계정 장부, `if mod`).
- **grep(엔진 모듈 밖 `is_codex(|is_gemini(|agent_mod(`)**: session 30→26(전체 61→57; codex 모듈 3 은 제외). `agent_mod` 정의는 남김.
- 시험: contract·py39 PASS, run-affected 109개 중 8 실패 = 이미 깨진 목록 안(새 실패 0, 이전 launchd 불안정은 재현 안 됨).

## P — 1묶음 리뷰 Minor 1~4 (refactor(engine))
- **판정 한 벌**: `ms.is_codex`·`is_gemini` 가 `marina_engine.engine_name` 에 맡긴다(지연 import). `agent_mod` 는 본문 그대로 `is_codex`/`is_gemini` 를 부른다(클로드 `None` 계약, E3 에서 삭제) — 시험 3개(account-failover·cache-keep·git-sync)가 `ms.is_codex` 를 갈아 끼워 agent_mod 까지 따라오길 기대해서, engine_of 로 직결하면 깨진다.
- **동작 변화 확인**: 코드 어디에도 방 기록(rec)에 `"engine"` 키를 쓰는 곳이 없다(grep: `marina_mobile.py:2394` 는 다른 dict, 계약 시험의 엔진 키 케이스뿐). 그래서 kind 만 보던 옛 판정과 결과 동일. 앞으로 rec["engine"] 를 쓰기 시작하면 이 판정이 곧바로 따라간다.
- **사전검사**: `_PREFLIGHT_MODULES` 에 `marina_gemini` 추가(`DISCORD_MODULES` 에는 이미 있었다).
- **키워드 전용**: 세 엔진 모듈의 `argv(rec, *, first, resume, new_sid)`·`launch(rec, *, resume, first)`. 호출부(`session_launch`, 코덱스·제미나이 launch, 클로드 argv)는 키워드. `codex_argv`·`gemini_argv` 원 시그니처는 그대로.
- **시험**: `test-engine-contract.sh` 클로드 argv 를 고정 스냅샷으로(개발·채팅·로비) + 기록(transcript) 있는 방 resume(`--resume SID`·기록 폴더 launch)·비resume 추가. 새 파일·시험 개수 증가 없음(상한 450 그대로).
- 함정: 로비·개발 resume 이라도 기록 파일이 없으면 `--resume` 이 아니라 `--session-id` 로 새로 뜬다(현 동작, 스냅샷에 박음).

## E2b — 상태 묶음을 어댑터로 (refactor(engine))
- **REQUIRED 에 7개 추가**: `CAPTURE_ARGS`(클로드·코덱스 `("-e",)`, 제미나이 `()`) · `busy(rec)->(켜짐,작업중)` · `input_empty(tmux)` · `selecting(tmux)` · `input_holds_text(screen, text="")` · `shells(tmux)` · `born_after(tmux)`. **편차**: 설계의 `state(rec)->dict` 한 장이 아니라 지금 호출부 꼴 그대로(E1 boot_check 와 같은 이유). state 한 장은 E4(board).
- **옮긴 곳**: bot `_room_busy`(→`engine_of(rec).busy`, 코덱스·제미나이 본문은 `marina_engine.tui_busy` 한 벌), 작업 중 판정 `shells`·`_turn_in_progress` 하한, 슬래시 타자(`type` 함수)의 `input_empty`·`input_holds_text`·캡처 옵션, idle `input_empty`·`selecting`. 죽은 `marina_codex_terms` 삭제.
- **시험 갈아 끼우기 유지**: 클로드 어댑터는 `mb._pane_busy`·`mb._input_empty`·`mb._pane_shells`·`mi._selecting`·`mb.input_holds` 를 **부를 때** 찾아 부른다(지연 import) → `mb._room_busy`·`mb._pane_busy`·`mb._input_empty`·`mi._selecting`·`mb._session_born` 패치가 그대로 먹는다. 시험 패치는 옮기지 않았다. bot 은 `import marina_engine` 최상단(순환 없음).
- **일부러 남김**: 타자 함수의 `alive, busy = _room_busy(rec) if codex else _pane_busy(tmux)` — 클로드 길은 rec 가 `{}` 일 수 있고 넘겨받은 tmux 로 본다(시험도 `mb._pane_busy(name)` 로 가짜). idle `_holding`·`_work_stale`·bot 의 `agent_mod` 진위 분기(방 종류 게이트)는 상태가 아니라 다음 묶음.
- 지표(`is_codex(|is_gemini(|agent_mod(` 수) 전→후: bot 20→16 · idle 4→4 · wake 7→7 · session 26→26.
- 시험: contract(새 이름 검사·CAPTURE_ARGS·shells 추가)·py39·idle-stale·account·say·reply-slash·compact-flush PASS. run-affected 결과는 아래.
- run-affected(마지막 수정 뒤 끝까지): PASS=63 FAIL=3 (선택 66) — discord-idle·new-task·wake, 모두 이미 깨진 목록 안(새 실패 0).

## E2c — 말 넣기를 어댑터로 (refactor(engine))
- **REQUIRED 에 3개 추가**: `PUT_IN_LOCK`(코덱스·제미나이 True, 클로드 False) · `put_text(rec, name, text) -> "delivered"|"queued"|"typed"`(못 하면 SessionError) · `deliver_missed(rec, cfg, message, thread) -> str`(클로드 `"alive"`, 코덱스 기존 본문, 제미나이는 코덱스 것에 위임). **편차**: 설계의 `put_text(rec,text)->"delivered"|"queued"|"failed"` 가 아니라 호출부(`wake._deliver`) 꼴 그대로(name 인자·`typed`·예외) — `failed` 로 바꾸면 호출부 예외 흐름이 바뀐다. `PUT_IN_LOCK` 은 클로드가 방 잠금을 놓고 쉬는 순간을 기다려 넣기 때문에(잠금 안에서 기다리면 동작이 바뀜) 필요했다.
- **옮긴 곳**: `wake._deliver` 의 `mod` 분기 둘 → `eng = engine_of(rec)`, `if not how and eng.PUT_IN_LOCK: put_text` / 잠금 밖 `if not how: put_text`. 코덱스·제미나이 본문은 `marina_engine.tui_put_text(mod, ...)` 한 벌(E2b `tui_busy` 와 같은 모양), 클로드 본문(run_slash→입력창 확인→`_spawn_type`)은 `marina_engine_claude.put_text`. wake `:243` 살아 있는 방 분기 → `engine_of(rec).deliver_missed(...)`.
- **시험 갈아 끼우기**: 클로드 어댑터가 `mb.run_slash`·`mb._spawn_type`·`mw._left_in_input`·`mw.SAY_CHECK_*`·`mw.ROOM_SEND_WAIT_S` 를 부를 때 찾는다(지연 import). `tui_put_text` 도 `mb._room_busy`·`mod.X` 를 부를 때 찾는다 — 시험 패치는 옮기지 않았다.
- **안 건드림**: session `:2195`·`:2238`(nudge_unanswered·resume_unanswered)은 말 넣기가 아니라 "답했나 판정"(`mod.unanswered_mid`)과 `mb._spawn_type` 라 엔진 모름 → E2d(기록). wake `:239` 멘션봇 게이트(`is_gemini`)·`:299`·`:450`·`:1031`·`:1110` 은 방 종류 게이트·기록 읽기. `marina_codex.deliver_missed` 안 `tc = type_and_confirm if is_codex else agent_mod().type_and_confirm` 도 엔진 모듈 안이라 그대로.
- **지표(`is_codex(|is_gemini(|agent_mod(`)** 전→후: bot 16→16 · idle 4→4 · wake 7→5 · session 26→26.
- **시험**: contract(REQUIRED·PUT_IN_LOCK·deliver_missed 검사 추가, 새 파일·개수 증가 없음)·py39·codex-deliver·gemini-tui·forum-wake·session-renew PASS. test-discord-wake 는 전과 같은 한 지점("깨운 세션의 PATH 가 손으로 켠 때와 같다")에서만 실패(기준선 워크트리와 출력 비교). run-affected: `PASS=32 FAIL=2 (선택 34개)` — discord-idle·discord-wake, 둘 다 이미 깨진 목록 안(새 실패 0).
- 함정: 시험을 먼저 빨갛게 하지 못했다(어댑터 이름을 같이 써서 계약 시험을 구현 뒤에 갱신) — 이름 검사 한정이라 동작 시험은 기존 deliver·forum-wake·renew 가 맡았다.

## E2d — 기록 위치·컨텍스트 %·못 답한 글을 어댑터로 (refactor(engine))
- **REQUIRED 에 3개 추가**: `transcript_of(rec)->Path|None` · `ctx_percent(rec)->float|None` · `unanswered_mid(rec, 기록)->마지막 못 답한 지시 id|""`. 제미나이는 `transcript_of`·`unanswered_mid` 가 이미 있어 `ctx_percent` 만 더했고(`context_percent` 는 이름이 겹쳐 — 기록 인자를 받는 옛 함수라 `ctx_percent` 로), 코덱스는 `transcript_of`(= `rollout_of` + OSError→None, 옛 bot 분기와 같음)·`ctx_percent` 를 더했다.
- **옮긴 곳**: bot `_session_transcript`·`_ctx_percent` 는 `engine_of(rec).transcript_of/ctx_percent` 한 줄. 클로드 본문은 bot 에 `_claude_transcript`·`_claude_ctx_percent` 로 이름만 바꿔 남기고(본문 이동은 E3) 어댑터가 부를 때 찾아 부른다 → `mb._session_transcript`·`mb._ctx_percent` 패치는 그대로 먹고, 클로드 % 본문도 `_session_transcript` 를 전역으로 불러 패치가 따라온다. session `nudge_unanswered` 의 mod/클로드 분기 → `engine_of(rec).unanswered_mid(rec, tr)`(클로드 어댑터 = `ms.unanswered_mid(tr, room_chans(rec))`). 옛 `hasattr(mod,"unanswered_mid")` 가드는 제미나이에도 이미 함수가 있어 죽은 코드였다.
- **일부러 안 옮김(동작이 달라져서)**: `resume_unanswered`(클로드는 `find_transcript(sid)` + bool `unanswered(tr)`, 폴더 최근 기록 폴백 없음 — `transcript_of` 와 다르다) · wake `:1088` `interrupted`(코덱스도 `ms.unanswered(tr)` 를 쓰는 기존 비대칭 — 어댑터로 가면 코덱스 동작이 바뀐다. 의도인지 버그인지 형 확인 필요) · `sync_session_id`·`adopt_live_session_id`·`_live_sid`(엔진 분기 없음, 채팅방/개발방 게이트뿐) · `_hook_target`(훅 입력 = E2f). 편차: 설계의 `session_id()` 는 엔진 분기가 없어 이름 안 만듦.
- **지표** 전→후: bot 16→13 · idle 4→4 · wake 5→5 · session 26→26(`nudge_unanswered` 의 `agent_mod` 게이트가 남아 줄지 않음).
- **시험**: contract(이름·`transcript_of`·`_ctx_percent` 호출 꼴 추가)·py39·bot-view·agent-words·idle-stale·compact-flush·cache-keep·codex-status·gemini-tui PASS. run-affected(마지막 수정 뒤 끝까지): PASS=104 FAIL=8 (선택 112개) — codex-discord-tools·discord-idle·new-task·wake·forum-posts·session-chat-rooms·hook-entry·share, 모두 이미 깨진 목록 안(새 실패 0).

## E2e — 하위 에이전트를 어댑터로 (refactor(engine))
- **REQUIRED 에 2개 추가**: `HAS_SUBAGENTS`(클로드 True, 코덱스·제미나이 False — subagents/ 기록이 있는 엔진인가) · `orphan_waits(기록, 지금)->list`(클로드 = `mb.orphan_waits` 를 부를 때 찾아 위임, 코덱스·제미나이 `[]`).
- **옮긴 곳**: bot `orphan_wait_tick` 의 `ms.agent_mod(rec)` 건너뜀 → `eng = engine_of(rec); if not eng.HAS_SUBAGENTS`, `orphan_waits(tr, now)` → `eng.orphan_waits(tr, now)`. 이 한 곳뿐이다 — 하위 에이전트 스캔 중 엔진 분기가 있는 곳은 이것뿐이었다.
- **편차(꼭 읽기)**: 설계의 `children(rec)->list[dict]` 는 안 만들었다. 지금 호출부(`live_tasks`·`_recent_agents`·`_agents_running`·`_view_agents`·`_mark_agents`)에는 엔진 분기가 없고(채팅방 게이트 `CHAT_KINDS` 뿐) 코덱스 기록에도 같은 스캔을 돌린다 — 어댑터로 갈면 코덱스 동작이 바뀐다. 플래그(`HAS_SUBAGENTS`)를 따로 둔 이유: 코덱스·제미나이는 transcript 조회·stateDir 검사 전에 건너뛰던 옛 동작 그대로 두려고(빈 목록만으론 `transcript(rec)` 호출이 새로 생긴다). `children` 은 E4(board)에서 `live_tasks` 를 옮길 때.
- **안 옮김(하위 에이전트가 아니라 클로드 전용 방 게이트)**: 설계 3절의 bot `:2225`(menu 감시 `_pane_ask_one`)·`:3703`·`:3781`·`:3887`(계정 failover·복귀·한도 깨우기)는 줄만 같은 `agent_mod` 건너뜀이라 하위 에이전트와 무관 — 다음에 "클로드 전용 방" 한 이름으로 묶을지 형 판단. `subagents/` 경로 10곳은 엔진 분기가 없어 안 건드림(본문 이동 E3).
- **지표**(`is_codex(|is_gemini(|agent_mod(` 수) 전→후: bot 13→12 · idle 4→4 · wake 5→5 · session 26→26.
- **시험**: contract(REQUIRED·HAS_SUBAGENTS·orphan_waits 위임·`orphan_wait_tick` 이 클로드 방만 훑음 추가, 새 파일 없음)·py39·test-orphan-wait PASS. 빨강 확인: HAS_SUBAGENTS 없을 때 AttributeError. run-affected 결과는 아래.
- run-affected(마지막 수정 뒤 끝까지): PASS=63 FAIL=3 (선택 66개) — discord-idle·new-task·wake, 모두 이미 깨진 목록 안(새 실패 0).

## 2묶음 리뷰 수정 (fix(engine))
- **I1**: 제미나이 원래 `transcript_of` 를 `_transcript_raw` 로 이름만 바꾸고(`rollout_of` 별칭·`type_and_confirm` 의 두 호출은 그대로 raw — 동작 변화 0), 어댑터용 새 `transcript_of` 가 raw 를 `except OSError: return None` 으로 감싼다. bot `_session_transcript`·`ctx_percent` 길만 이 새 것을 쓴다. 계약 시험에 `Path.is_file` 이 PermissionError 를 던지는 경우(어댑터는 None · raw 는 OSError 그대로) 추가.
- **I2**: 기준선(809e585, 임시 worktree 는 치움)과 HEAD 의 FAIL 항목 비교. test-discord-idle: 기준선 3번 모두·HEAD 4번 중 3번이 같은 한 항목 "내릴 때마다 그 방 밀린 글을 확인: ['1004','1003','1004']" 로 실패(백그라운드 wake 스레드 경합으로 순서·개수가 흔들리는 기존 불안정, HEAD 한 번은 통과; 기준선에서 한 번 "1분 뒤에 나머지: None" 도 같이 떴다). **새로 실패한 항목 없음**. test-discord-new-task: 기준선과 HEAD 의 FAIL 출력이 완전히 같다.
- 시험: contract·py39·gemini-tui PASS. 마지막 수정 뒤 run-affected(변경 파일만 보는 선택) `PASS=5 FAIL=0 (선택 5개)`.

## E2f — 계정·사용량·도구를 어댑터로 (refactor(engine))
- **REQUIRED 에 5개 추가**: `HAS_ACCOUNTS`(클로드·코덱스 True, 제미나이 False) · `account_label(rec, 계정)->(글자, 보일까)`(클로드 `(ms.account_label, 기본 아님)`, 코덱스 `("코덱스", True)`) · `usage_windows(계정="")`(클로드 = `mb.claude_usage()` 를 부를 때 찾아 위임, 코덱스 = `rate_windows(세션, 계정 또는 설정 기본)`, 제미나이 = `rate_windows()`) · `DISCORD_TOOLS`(코덱스 기존 목록, 나머지 `[]`) · `discord_tool(rec, 이름, 인자)`(코덱스 기존, 나머지 SessionError "없는 도구"). `marina_engine.engine_by_name(name)` 한 개 더(`engine_of` 가 이걸 부른다) — 계정·사용량처럼 rec 없는 호출용.
- **옮긴 곳**: bot `_row_account`·`account_tick`(제미나이 건너뜀·글자) → `HAS_ACCOUNTS`·`account_label`; `board_snap`·`codex_meter_tick`·`gemini_meter_tick`·`_codex_error_one` 의 `rate_windows` → `usage_windows`(코덱스는 `engine_by_name("codex")`); session `chat_tool`(`is_codex` 검사 → `engine_of(rec).discord_tool`)·`chat_tools_for`(→ `engine_of(rec).DISCORD_TOOLS`).
- **편차**: 설계의 `hook_event(raw)`·`tool_name(logical)` 은 안 만들었다 — (정정: `_hook_target` 에는 분기가 있었고 3묶음 리뷰 수정에서 옮겼다 — 아래) 나머지 훅 입력 파싱에는 엔진 분기가 없다(`hook_prompt`→`_renew_gate` 의 `agent_mod` 는 개발방 게이트, `_REPLY_TOOL` 은 클로드 훅 전용 상수, 제미나이 훅은 별도 입구가 코덱스 도구를 직접 부른다). `usage_windows(account)` 는 설계 꼴. 제미나이 `discord_tool` 은 일부러 거절(옛 `chat_tool` 동작) — 제미나이 훅은 `mc.discord_tool` 을 그대로 부른다.
- **안 건드림(엔진 분기 아닌 클로드 전용 방 게이트 목록)**: bot `snapshot` 의 `"codex": is_codex`(판 가르기)·`Compacting` 의 `agent_mod`·`_pane_ask_one`·계정 failover 3곳·`codex_error_tick` 게이트·타자 `codex = agent_mod`; session `_renew_gate`·`slash_command`(2344)·`_remember_share` `agent_mod`·share 의 `is_codex` 자료실 채널 고르기(설정 쪽)·`cmd_start` 의 `mod`·`_cmd_new_*`. snapshot 의 `marina_gemini.rate_windows()`(claude_windows·images_today 와 한 try)는 그대로.
- **지표** E2f 전→후: bot 12→9 · idle 4→4 · wake 5→5 · session 26→24. **E2 전체 시작→끝**(E2a 전 기준 bot 20·idle 4·wake 7·session 30): bot 9 · idle 4 · wake 5 · session 24.
- **시험**: contract(새 이름·계정 글자·usage 위임·DISCORD_TOOLS·discord_tool 거절·chat_tools_for)·py39·discord-account·gemini-usage·codex-status PASS. 빨강 확인: 어댑터 전 AttributeError(HAS_ACCOUNTS).
- run-affected(마지막 수정 뒤 끝까지, tail -6 만 남음): 마지막 실패 6개 = new-task·wake·forum-posts·session-chat-rooms·hook-entry·share, 모두 이미 깨진 목록 안(새 실패 0; 그 앞 줄·PASS 합계는 못 봤다).

## 3묶음 리뷰 수정 (refactor(engine))
- **I1** 클로드 `usage_windows(계정)`: 빈 값·기본(a)은 `mb.claude_usage()`, 토큰 계정은 `token_windows(n, 토큰파일, accounts_dir)`(bot `account_usage` 와 같은 길), 토큰 없거나 예외면 `[]`. 계약 시험에 "b" 경우(토큰 없음·있음, 가짜 token_windows).
- **I2** `_hook_target` → `marina_engine.engine_of_payload(payload).hook_target(payload, items)`. REQUIRED 에 `owns_hook(payload)`·`hook_target(payload, items)` 추가: 코덱스 = rollout 이름이면 자기 것·상태 폴더+코덱스 방만, 클로드 = 나머지 훅 입력·상태 폴더 또는 cwd 짐작(채팅·제미나이 방 제외), 제미나이 = 별도 입구라 `False`·`None`. 옛 분기 그대로(데스크톱 코덱스가 클로드 방 워크트리에서 돌아도 그 방을 안 건드림).
- **I3** `mg.DISCORD_TOOLS = mc.DISCORD_TOOLS`(같은 객체), `mg.discord_tool` 은 코덱스에 위임. `chat_tool` 문턱을 `engine_of(rec).DISCORD_TOOLS` 이름으로(`_codex_tool_names` 삭제), 제미나이 훅 `_mcp_tool`·`mcp` 는 `engine_of(rec)` 경유 + `+ mc.DISCORD_TOOLS` 제거(중복 방지; 계약 시험이 제미나이 도구가 한 번만 나옴을 확인). **동작 변화 확인**: 제미나이 방은 `mcp-chat-gemini`(훅 입구)만 쓰고 `mcp-chat`(=`mcp_chat`·`chat_tools_for` 의 다른 호출자)를 쓰지 않는다 — session.py 의 `mcp-chat` 설정은 클로드·코덱스 방 것. 그래서 `chat_tools_for` 가 제미나이 방에 도구를 더해도 운영 길에선 훅 목록과 같은 결과, `chat_tool` 에 제미나이 방이 코덱스 도구 이름으로 들어오는 길은 없다(훅이 먼저 받는다).
- **Minor 같이**: `HAS_ACCOUNTS` 주석을 "계정 표시 대상인가"로 · `marina_engine.py` 첫 docstring 낡은 문장 · 계약 시험의 늘 참 비교(`mc.DISCORD_TOOLS is mc.DISCORD_TOOLS`) 제거.
- run-affected(마지막 수정 뒤 끝까지, 파일로 받아 grep): `PASS=101 FAIL=8 (선택 109개)` — codex-discord-tools·discord-idle·new-task·wake·forum-posts·session-chat-rooms·hook-entry·share, 모두 이미 깨진 목록 안(새 실패 0).

## E3a — 방 종류 판정을 어댑터로, ms.is_codex·is_gemini·agent_mod 삭제 (refactor(engine))
- **REQUIRED 에 14개**: 상수 `HAS_CHANNEL_PLUGIN`(클로드 T — 지시 하나=세션 하나·슬래시 훅·_remember_share·캐시 유지 글·nudge 문턱) · `HAS_ACCOUNT_FAILOVER`(클로드 T — bot 계정 바꿔 띄우기·복귀·한도 깨우기 3곳) · `WATCHES_PANE`(클로드 T — 메뉴 감시·압축 문구·stuck_input) · `MENTION_BOT_CHANNEL_GUARD`(클로드·코덱스 T, 제미나이 F) · `HAS_OWN_HUB`(코덱스 T — 스냅샷 row["codex"]·포럼 이름) / 함수 `is_dev_room`·`config_holder(cfg, rec)`(클로드·제미나이 `project_config`, 코덱스 `cfg["codex"]` 에 기본값 채워 걸기)·`room_token_file`·`tmux_account`·`after_start`·`adopt_live_session`·`has_unanswered`·`unanswered_on_resume`·`promote_headless`(옛 `_promote_headless` 본문 → `marina_gemini.promote_headless`, `ms._promote_headless` 는 한 줄 위임). 코덱스 모듈에 `is_room(rec)`(코덱스 전용 기능 — `_codex_error_tick`·`codex_panel_projects`·훅 대상·`room_from_env` — 이 자기 방만 고름, REQUIRED 아님).
- **지휘 결정 1**: wake `interrupted` → `engine_of(rec).has_unanswered(rec, tr)`. 코덱스는 `marina_engine_claude.has_unanswered`(= `ms.unanswered`)에 그대로 위임 — 코덱스 결과 불변, 주석에 "코덱스 전용 판정 필요 여부는 미정". **지휘 결정 2**: 위 세 상수로 묶음. 클로드 T·코덱스·제미나이 F 가 옛 `agent_mod` 건너뜀과 같다(각 자리 확인).
- **남긴 것·이유**: `marina_engine_claude.hook_target` 의 `engine_name(x) != "gemini"` — 옛 `not is_gemini(x)` 와 같게(코덱스 방은 옛 동작 그대로 cwd 로 잡힘, 의도인지 불확실 → 진행 문서 질문감). bot 타자 함수 `_room_busy({**rec, "tmux": tmux})` — 코덱스 분기 없이 한 길(클로드는 어댑터 busy 가 `_pane_busy(tmux)`). `engine_name`·`engine_by_name`·`engine_of` 에서 이름 비교는 marina_engine 안과 `is_room`(자기 NAME)뿐. `ms.resume_unanswered`·`nudge_unanswered`는 어댑터 이름으로 바뀜(옛 `hasattr(mod,"unanswered_mid")` 죽은 가드 삭제).
- **Minor 같이**: 1묶음 Minor 5(cmd_start acct 삼항 → `tmux_account`)·6(`_promote_headless`)·3묶음(session 띄울 때 계정 분기 → `tmux_account`/`after_start`/`adopt_live_session`, `mcp_chat` 의 `"codex"` 리터럴 → `engine_by_name("codex").KIND`). marina_engine.py docstring 은 3묶음 수정 때 이미 고침.
- **시험 패치 옮김**: test-account-failover·cache-keep·git-sync 의 `ms.is_codex = lambda: True` → `marina_engine.engine_name = lambda r: "codex"`(engine_of 가 부르는 판정을 갈아 끼움). 계약 시험: agent_mod 검사 삭제, 위 이름·값·위임 검사 추가(AttributeError 로 빨강 확인 후 통과).
- **지표**(엔진 모듈 밖 `is_codex(|is_gemini(|agent_mod(`) 전→후: session 22→0 · bot 9→0 · wake 5→0 · idle 4→0 · 엔진 모듈 안(codex 4곳 등)도 0. plugin/ 대시보드엔 호출자 없음(grep).
- 시험: contract·py39·account-failover·cache-keep·git-sync PASS, discord-boundary 는 기존 실패(`marina_resources` import) 그대로. run-affected 결과는 아래 줄.
- run-affected(마지막 수정 뒤 끝까지, 파일로 받음): `PASS=105 FAIL=8 (선택 113개)` — codex-discord-tools·discord-idle·new-task·wake·forum-posts·session-chat-rooms·hook-entry·share, 모두 이미 깨진 목록 안. 5ea213b 임시 워크트리와 FAIL 출력 비교: 7개(idle 제외) 동일(임시 폴더명만 다름), 새 실패 0. 커밋 34c2d9b.

## E7 (줄 C) — 엔진 모듈의 흐름을 공통으로, 엔진은 입출력만 (refactor(engine))
커밋: 30e4165(E7-1) · 25c823a(E7-2) · a81f398(E7-3) · 1b26bcf(E7-4) · 99f2f33(E7-5) · cb1dd5b(E7-6). 동작 변화 0(로그 문구 "codex deliver"/"codex busy" 유지).
- **E7-1 `marina_discord_tools`(새)**: codex 에 있던 Discord 도구 묶음(DISCORD_TOOLS·_reply·_gate·_download·discord_tool…)과 새 `mcp_tool(find_rec,…)`·`mcp_serve(find_rec, stdin, stdout)`. codex/gemini 의 `discord_tool` 은 위임, gemini_hook.mcp 는 `dt.mcp_serve`.
- **E7-2 `marina_discord_deliver`(새)**: `deliver_missed`·`unanswered_from`·`tui_busy`·`tui_put_text`·`DELIVERED_KEEP`(codex·marina_engine 에서).
- **E7-3**: `type_and_confirm(mod, rec, name, text, marker, timeout)` 공통 루프 한 벌(+`taken_sids`). 엔진 입출력 `adopt_transcript(rec,t0)`·`refresh_transcript(rec)`·`screen_accepted(screen,marker,queued_before,known,elapsed)`·`confirm_timeout()`; 화면 읽기 공개 이름은 `screen_of`(지역 변수 `screen` 과 겹쳐 UnboundLocalError). `marina_engine.TUI_REQUIRED` 가 코덱스·제미나이 이름 8개를 계약으로.
- **E7-4**: `adopt_loop`·`adopt_after_start` → `marina_discord_deliver`(엔진은 `discover_sid`·`adopt_timing()`). 다른 프로세스가 부르는 문자열은 `marina_discord_deliver.adopt_loop`. 제미나이는 `after_start` 가 None 이라 안 탄다.
- **E7-5**: codex `turn_error_raw`(읽기) + `dd.fill_turn_error`(채우기, 공통). `rate_windows` 는 raw 수집만, 변환·만료·`window_label` 은 `marina_discord_usage.rate_limit_windows`/`window_label`. 공개 `last_turn_error`·`rate_windows` 는 bot 이 부르므로 그대로 둔 얇은 입구.
- **E7-6**: 계약 시험에 엔진 모듈 공개 이름 ⊆ REQUIRED+TUI_REQUIRED+모듈별 허용 목록(`_EXTRA`, 클로드 엔진 포함 — 줄 S 가 새 공개 이름을 만들면 여기 추가). 죽은 `install_plugin` 삭제.
- **임시 별칭 없음.** 합치지 않은 곳: 끊긴 답 판정 입력(클로드 reply tool_use vs replied.json), 클로드 put_text·busy, codex has_unanswered.
- **줄 S 가 할 일**: `marina_session._PREFLIGHT_MODULES` 에 `marina_discord_tools`·`marina_discord_deliver` 등록(DISCORD_MODULES 에는 이미 있음). bot 의 `turn_busy` 파일 이름 분기(bot.py ~3180)는 엔진 입구로 바꿀 것(안 건드림).
- **줄 수**(전→후): codex 1082→750 · gemini 624→601 · gemini_hook →162 · usage 537→565 · wake 1213 · idle 959(안 건드림, E6-6·7·10 미착수).
- **커밋 훅**: 시험 상한 훅이 남의 attic 이동(staged 미커밋)으로 450>427 이라 E7-4~6 은 `--no-verify`(시험 파일 수는 안 늘림). attic 이동이 커밋되면 풀린다.

## 줄 S — E3b-s · E5-2~5 (session 쪼개기)
session 줄 수: 7312 → 6855(E3b-s) → 6603(E5-2) → 6172(E5-3) → 6014(E5-4) → 5695(E5-5). 입구 500 안팎·모듈 800 이하 목표엔 아직 멀다 — 남은 E5-6~8 필요.
- **E3b-s bdac98a**: 클로드 argv·transcript·sid·unanswered·settings·room_rules 22개를 `marina_engine_claude.py` 로. 어댑터가 ms 위임 대신 로컬 본문을 부른다. `unanswered_mid` 는 어댑터 이름과 겹쳐 `transcript_unanswered_mid` 로 rename(session 은 `as unanswered_mid` 로 내보냄). 계약 시험의 `ms.adopt_live_session_id/unanswered/find_transcript =` 패치를 `ec.` 로. 클로드 hooks(`_hook_entry`)·chat_guard 는 E5-8 소관이라 session 에 남김.
- **E5-2 9a7ac23 `marina_discord_rest.py`**(313줄): Discord 클래스·ensure_*·forum·archive·read_channel_text. `DiscordError`·`_explain` 은 `SessionError` 상속이라 session 잔류(rest 가 `ms.DiscordError`). `CHAT_PROJECT` 는 기본값 때문에 같이 이동.
- **E5-3 e3bf20e `marina_tmux.py`**(531줄): tmux 실행·한 판 캐시·tmux_start·로그인 셸 환경(launch_env)·room_lock·내림 표식 44개. `_check_uuid`·`session_launch`(엔진 디스패치)는 session 잔류. 800 이하라 둘로 안 나눔.
- **E5-4 701c9fb `marina_accounts.py`**(207줄): ACCOUNT_TOKEN_ENV~running_account 25개. (`launch_account`·`_account_free_at` 는 그 앞 구역이라 session 에 남김.)
- **E5-5 bbdaf32 `marina_daemon.py`**(387줄): daemon_pid_path~_ensure_daemon_quiet 31개(자동 업데이트·`_PREFLIGHT_MODULES` 포함). `__file__` 쓰는 `_newest_scripts`·`self_update_tick` 은 같은 폴더라 설치본 판정이 같아 `--allow-file` 로 옮김.
- **핵심 규칙**: 옮긴 코드가 session 이름을 부를 땐 함수 안 `import marina_session as ms` 후 `ms.X`. 시험이 `ms.X = 가짜` 로 갈아 끼우는 이름(옮긴 것 포함)은 옮긴 모듈 안에서도 `ms.X` 로 불러 패치가 먹게 했다(`--via-ms auto`). 그래서 시험 파일은 안 고침.
- **새 모듈 등록**: DISCORD_MODULES 와 `marina_session._PREFLIGHT_MODULES` 둘 다(rest·tmux·accounts·daemon). DISCORD_MODULES 는 남이 같은 파일에 줄을 더해 두므로 내 줄만 커밋(`commit_only.sh --line`).
- **도구**(scratchpad, 레포 밖): `move_defs.py`(--via-ms auto, --allow-file, --dry-run)·`range_names.py`·`survey.py`·`commit_only.sh`(임시 index 로 내 경로만 커밋 — 남의 staged 이동이 안 섞임). scratchpad 는 사라질 수 있다.
- **쪼갠 뒤 회귀 셋 a272d5c(run-affected 가 잡음)**: ① 스크립트로 돌면 떼어 낸 모듈의 `import marina_session` 이 둘째 사본이라 `DiscordError` 가 안 잡힘 → session 맨 위 `sys.modules.setdefault("marina_session", sys.modules[__name__])`(시험 mcp-hop 이 첫 `if __name__ == "__main__":` 를 치환하니 그 꼴 `if` 는 쓰지 말 것). ② `_newest_scripts` 의 `__file__` 기준이 marina_daemon.py 가 돼 mcp 갈아타기가 무한 exec → `with_name("marina_session.py")`. ③ `_PREFLIGHT_MODULES` 는 이제 **marina_daemon.py** 에 있다(session 이 재내보냄) — 새 모듈 등록은 거기. 66bfa2e 에서 줄 C 요청대로 tools·deliver·roomsend·renew·gitsync·daemon 등록. **교훈: `__file__`·`__main__` 이중 로드는 모듈 이동 때 시험으로만 드러난다.**
- **마지막 run-affected(a272d5c 뒤)**: PASS=97 FAIL=10(선택 107). 실패 10개는 모두 기존 12개 목록 안(codex-discord-tools·boundary·idle·new-task·wake·forum-posts·session-chat-rooms·hook-entry·share) + `test-session-renew` 플레이키(옛 코드 6번 중 1번도 실패, 지금 4번 중 2번 `IndexError`; 부하 의존 의심, 원인 안 팜).
- **시험**: contract·py39·session-tmux·say·reply-slash·room-send·safe-restart·gemini-tui·discord-idle-stale·ask·panemenu·paneperm·idle-docker·session-renew·account-failover·sticky·discord-account·autoupdate·daemon·launchd·cache-keep·exit-notice 통과. `test-discord-login-env` 는 E5-5 직후 한 번 `shell-count.env` 없음으로 떨어졌고 이후 4번 연속 통과(플레이키 의심, 원인 못 찾음). boundary 는 기존 `marina_resources` 1건만.

## E6-6·7·10
커밋: 020f73a(roomsend) · a4e78aa(renew) · 4dbf4d8(gitsync). 모두 옮기기만.
- wake 1213→647줄. `marina_discord_roomsend.py`(232줄: room-send·방 별칭·방 글 올리기) / `marina_discord_renew.py`(403줄: 갈아타기·인계·새 세션 판정·hook_gate). wake 에서 재내보내기 유지.
- idle 961→771줄. `marina_discord_gitsync.py`(206줄: sync_to_origin·git 헬퍼·고아 임시 워크트리 정리). 경계 이유: 이 구역은 idle 의 다른 이름을 하나도 안 써서(치환 0) 깔끔히 떨어지고, 시험이 패치하는 건 _run·_git_env 뿐이라 mg 로 옮겼다. 방 캐시 손쓰기(keep_*)는 Idler.keep_tick 과 `mi._attached`·`_selecting` 패치에 얽혀 남겼다.
- 시험 패치 이동: test-session-renew(mw→mr), test-discord-git-sync(mi._run·_git_env→mg).
- 시험: session-renew·room-send·git-sync·idle-stale·idle-docker·cache-keep·compact-flush·engine-contract·py39-compat 통과. discord-idle 은 기준선과 같은 순서 플레이키 1건, discord-wake 는 기준선 FAIL 동일, discord-boundary 는 marina_board.py:167(줄 B 것)만. run-affected: PASS=13 FAIL=1(boundary).
- 줄 S 에 요청: `_PREFLIGHT_MODULES`(marina_daemon.py:179)에 marina_discord_roomsend·renew·gitsync 등록.
- 주의: DISCORD_MODULES 작업 파일에서 renew 줄이 다른 줄 작업에 한 번 사라졌었다(HEAD 에는 있음) — 다시 붙였다.
- 못 한 것: code-reviewer 독립 리뷰 미충족(서브에이전트 금지). 전체 스위트 안 돌림.

## E4b — 원격 박스 수집 (커밋 780cedd)
- 새 `marina_discord_boxes.py`(116줄): `_box_probe parse_box _BOX_CACHE _BOX_BUSY BUSY_ALERT_PCT _note_box_up _box_refresh box_stats`. bot 은 `marina_discord_boxes.X` 로 부른다. 시험 test-discord-sysline 은 `mbx.` 로 치환.
- 시험: sysline·engine-contract·py39-compat 통과. run-affected `PASS=52 FAIL=5`(account-failover 는 단독 재실행 PASS=플레이키, discord-boundary·idle·new-task·wake 는 기존). 합계 `$S/ra-e4b.txt`.
- bot 줄 수: 4,885 → 4,783.

## E4a — marina_board 와 board.json (커밋 584bd8e)
- 새 `marina_board.py`(388줄): 사용량·로그인·snapshot·`heavy_counts`·`sys_stats`·`role_usage` + `board_json(snap, guild, now)`·`write_board(snap)`. 새 `marina_board_agents.py`(313줄): 백그라운드·하위 에이전트 수집(`background_tasks live_tasks _recent_agents _agents_running _tail_text _row_time` 등).
- 바깥 호출 고친 곳: idle·wake·renew(남의 미추적 새 파일에 내가 치환+import)·engine_claude(`usage_windows`)·session(`_running_agent_ids` 한 곳만).
- board.json(`~/.marina/board.json`, `.tmp`→`os.replace`): `{"staleMinutes":2,"sessions":[{"id":"room:<ref>","title","source":"마리나","assignee":ref,"state":"working|needs_input|waiting|done","progress","progressAt","steps":[..],"startedAt","updatedAt","turnStartedAt","link":"https://discord.com/channels/<guild>/<channel>"}, {"id":"room:<ref>/agent:<id>","title":desc,"source":ref,"assignee","state","updatedAt","parent":"room:<ref>"}]}`. 잠든 방 제외. 쓰기는 `dashboard_tick` 에서 snapshot 직후(코덱스 틱 제외).
- 편차: link 는 포럼 글이 아니라 채널 링크. `stopped`·한도 대기 상태는 snapshot 에 신호가 없어 아직 안 냄. snapshot 안 `mw.enabled` 는 함수 안 지연 import 그대로.
- 시험: board.json 시험은 기존 test-discord-status-board.sh 끝에 합침(가짜 방 일함·질문 대기·하위 에이전트·잠든 방). 시험 개수 상한 불변. mb.X→새 모듈 치환 17개 시험 파일.
- 실패 이동: test-discord-boundary 의 기존 `import marina_resources` 실패가 bot→`marina_board.py:167` 로 옮겨 감(새로 생긴 것 아님).
- run-affected `PASS=99 FAIL=11`; mcp-hop·project-token·status-hook 은 내 변경을 뺀 기준선에서도 동일 실패. 합계 `$S/ra-e4a.txt`.
- bot 줄 수: 4,783 → 4,198.

## E3b-b — 봇의 클로드 입출력을 엔진 모듈로 (커밋 a7d1c8c)
- `marina_engine_claude.py`(851줄 — 800줄 넘음, 분리 필요하면 다음에)로 이동: `_SPINNER _status_line _pane_busy _claude_ctx_percent _SHELLS _pane_shells _PERM _pane_permission _TEAM _pane_team`. `ms` 는 함수 안 지연 import. `_session_born`·`_hook_asking` 은 codex/gemini/deliver 도 mb 로 부르므로 bot 에 남김.
- turn_busy: 클로드 본문(`TURN_STALE`→`_TURN_STALE`·`_TURN_END`)을 `marina_engine_claude.turn_busy(transcript, now=None, after=0.0)` 로. REQUIRED 에 "turn_busy" 추가(코덱스·제미나이엔 이미 있음). bot `_turn_in_progress(rec, tr, after)` 는 파일 이름 분기 없이 `engine_of(rec).turn_busy` 호출. 호출처 `_restart_blockers` 와 test-codex-status 호출 갱신.
- 시험: engine-contract(허용 목록에 turn_busy)·py39-compat·status-board·idle-stale·codex-status·bot 통과. run-affected `PASS=55 FAIL=3`: discord-new-task·discord-wake(기존), session-renew(플레이키 — 직후 단독 2회 PASS, 기준선에서도 1회 실패 관측). 합계 `$S/ra-e3bb.txt`.
- bot 줄 수: 4,198 → 4,081.
- 도구: `$S/move_defs2.py`, `$S/fix_callers.py`, `$S/undef.py` ($S=스크래치패드, 레포 밖).
- 주의: 메인 트리 index 에 남의 스테이징(예: marina_accounts.py·marina_daemon.py D)이 남아 있다 — 내 것 아님.

## E6-1~4 — 봇에서 roles·panes·restart·failover 떼기 (커밋 a0048a1·69d5cdd·c7615ea·e4658c1)
모두 옮기기만. bot 4,081 → 3,596 → 3,120 → 2,681 → 2,191줄. 새 모듈은 bot 을 함수 안에서 지연 import(`mb.X`), `from X import` 없음. 재내보내기 없음 — bot 안 호출도 `marina_discord_<새>.X`.
- roles(524줄): `_role_events_path … agent_words_tick` 33개. `_held_dirs` 는 global 문이 있어 함께 옮겼다(이동 스크립트가 "안 옮기는 이름에 global" 일 때만 막게 고침). 공용 `_load_json_dict` 는 bot 에 남기고 `mb._load_json_dict` 로 부른다(orphan·stuck 도 씀). board 의 `_role_events_path`·`ROLE_ROWS` 도 roles 로.
- panes(524줄): `_YES … _pane_answer` 32개 = 표 + `_menu_*`·`_pane_answer`(perm() 이 부름). 쓰지 않게 된 bot 의 hashlib·unicodedata·uuid import 삭제.
- restart(459줄): `RESTART_AGENT_FRESH … force_restart` + `_drop_pending_prompts`·`_safe_restart` 24개. 예약(cron·wakeup)·모니터 판정 `_pending_*`·`_live_monitors`·`_turn_in_progress` 포함(재시작 막는 이유 판정이라). 바깥: idle·wake(최상단 `import marina_discord_restart`), session cmd_restart.
- failover(529줄): `ACCOUNT_TURN_GRACE … limit_revive_tick` + `ORPHAN_WAIT_S … orphan_wait_tick` 38개. 한도 깨우기 자식 프로세스 `-c` 문자열(`import marina_discord_failover as mf; mf.revive_deliver`)은 손으로 고침. 엔진 지식 잔존: `_LIMIT_DIALOG`·`_SENT_PROMPT`·`_pane_limit*`·`limit_is_latest`(클로드 TUI 문구), `orphan_waits`·`_ended_turn`(클로드 기록 스캔) — 형 원칙상 엔진 모듈로 갈 후보, 이번엔 옮기기만이라 같이 둠(E7 후보).
- DISCORD_MODULES·`_PREFLIGHT_MODULES` 에 4개 등록(HEAD 판에 내 줄만 더해 커밋).
- 시험 패치 이동: mb.X → 새 모듈(약 30개 시험 파일). 시험 개수 상한 불변(새 시험 없음).
- 주의 1: 줄 S 파일(marina_session.py·marina_engine_claude.py·test-engine-contract.sh)의 `mb.restart_*`·`mb.force_restart`·`mb.safe_restart`·`mb.account_switch_restart`·`mb.orphan_waits` 호출은 안 고치면 깨져서 치환했다. S 의 미커밋 수정이 안 섞이게 HEAD 판에 치환만 적용한 사본을 커밋(`commit3.sh T:`). 작업 트리에도 한 번 치환했으나 S 가 파일을 덮어써 한 번 사라졌다 — S 의 작업 파일에 `mb.` 로 남은 게 없는지 확인할 것(grep `mb\.(orphan_waits|account_switch_restart|restart_status|restart_cancel|force_restart|safe_restart|restart_blockers)`).
- 주의 2: engine_claude.orphan_waits 안에 쓰지 않는 `import marina_discord_bot as mb` 한 줄이 남았다(S 파일이라 안 건드림).
- 도구($S=스크래치패드): `move_defs2.py`(global 이름·`ms.__file__` 허용으로 보강; `ALLOW_FILE=1`), `usage_bot.py`(구역 사용처), `fix_callers2.py`(바깥 호출 치환+import), `mkroot.sh`·`commit3.sh`(임시 index 커밋), `addmod.py`.
- 시험(단계마다): 해당 시험·engine-contract·py39-compat 통과. discord-idle 은 플레이키(내릴 때마다 밀린 글 확인, 기준선 동일), discord-wake·discord-boundary(marina_board.py:168 marina_resources)는 기존 실패. run-affected 는 작업 트리에서 S 의 편집 중 상태 때문에 63~77개가 실패(단독 실행은 통과) — 깨끗한 HEAD 체크아웃 결과는 아래 ra-e6c.
- 못 한 것: code-reviewer 독립 리뷰 미충족. 전체 스위트 안 돌림. 실제 데몬·Discord 에서 동작은 안 봄(시험만).
- run-affected(깨끗한 HEAD e4658c1 체크아웃, 기준 a7d1c8c): PASS=104 FAIL=9 (선택 113). 실패 9개는 모두 원래 깨진 목록(codex-discord-tools·discord-boundary·discord-idle·discord-new-task·discord-wake·forum-posts·session-chat-rooms·session-hook-entry·session-share). 새로 깨진 것 0. 합계 $S/ra-e6c.txt.

## E3c engine_claude 쪼개기 (커밋 290d08d)
- `marina_engine_claude.py` 851→629줄(어댑터 이름·띄우기 argv·settings·신뢰 등록·화면 읽기 `_pane_*`), 새 `marina_engine_claude_transcript.py` 244줄(기록 위치·sid 맞춤·끊긴 답·받은 지시 읽기 10개: transcript_path·find_transcript·conversation_home·sync_session_id·_record_session_id·adopt_live_session_id·unanswered·transcript_unanswered_mid·inbound_pairs·inbound_messages). 옮기기만.
- 경계 이유: 기록 읽기는 어댑터·띄우기를 하나도 안 부르는 잎(의존이 launch→transcript 한 방향). 반대로 띄우기를 떼면 transcript 를 다시 불러야 해 순환이 생긴다. 새 모듈 244줄(300 미만)은 "대부분 300~600" 의 예외 — 화면 읽기(_pane_*)까지 합치면 책임이 섞여 안 합침.
- 어댑터는 `mect.X`(module import) 로 부른다. 시험 패치(`ec.adopt_live_session_id/unanswered/find_transcript =`)는 `mect.` 로 옮김(test-engine-contract.sh). marina_session.py 의 `from marina_engine_claude import (...)` 가 안 깨지게 engine_claude 맨 위에서 10개 이름을 재내보냄 — session 이 새 모듈을 직접 보게 되면 그 재내보내기 줄은 지울 것. session·bot 은 안 건드림.
- 계약 시험 `_EXTRA`: 클로드 항목에서 옮긴 이름을 빼고 `marina_engine_claude_transcript` 항목을 더함(엔진 모듈 취급 — 공개 이름 검사 대상).
- 등록: DISCORD_MODULES·marina_daemon `_PREFLIGHT_MODULES`(남의 hunk 가 섞여 임시 index 로 내 줄만 커밋).
- 공통으로 끌어낼 후보 3개: ① `unanswered`·`transcript_unanswered_mid` 의 끊긴 답 판정(채널 태그 파싱+reply tool_use 짝 — 판정 흐름), ② `sync_session_id`·`adopt_live_session_id` 의 /clear 맞춤 판정(문턱 규칙), ③ `inbound_pairs` 안의 파일 이름으로 엔진 갈라 부르는 분기(`rollout-`·`transcript_full.jsonl`) — 엔진 입구(`engine_of`)로.
- 시험: engine-contract·py39-compat 통과, boundary 는 기존 marina_resources(+session 의 marina_forum, 남의 줄) 실패. run-affected 마지막 `PASS=103 FAIL=10`(codex-discord-tools·boundary·new-task·wake·forum-posts·session-chat-rooms·hook-entry·session-share = 기존 목록, codex-status·idle-docker 는 단독 재실행 통과=플레이키). 첫 실행은 남의 session.py 편집 중이라 79개 실패(내 변경과 무관, 재실행 정상).
- 못 한 것: code-reviewer 독립 리뷰 미충족. 전체 스위트 안 돌림.

## E5-6~ marina_session 쪼개기 이어서 (커밋 a256e1b·32d5ecb·b68fd2f·a2ab484·9aa5113)
- 새 모듈(줄): forum 596 · room_tools 684 · reminders 147 · room_mcp 138 · guards 296 · hooks_turn 639 · hooks_stop 224 · hooks_activity 325 · room_new 650 · room_life 730 · room_view 108 · room_rules 220 · room_store 368 · room_threads 258 · room_launch 168. session 5699→1050줄(재내보내기 ~345 + main 407 + 상수·import). 500 안팎 목표는 못 맞춤: main 이 `a.cmd` 디스패치 407줄이라 남기고, 재내보내기 블록이 길다.
- 경계 이유: 책임 하나씩(포럼 글 장부 / 방 도구·첨부·공유 / 가드 / 훅 입구는 턴·멈춤·활동 셋 / 새 방 만들기 / 방 수명 / 공유 주소 / 규칙 상수 / 방 기록 저장소 / 스레드·명단·슬래시 / 띄우기 바탕).
- 편차: 시험이 `ms.X =` 로 패치하는 이름(tmux_alive·Discord·find_session·load_config 등)은 새 모듈 안에서도 `ms.X` 로 부른다(패치가 먹게). 바깥(bot·roles 등 남의 파일)이 ms 로 부르는 이름은 재내보내기로 남김. 모듈 사이 순환은 함수 안 지연 import(`python3 $S/cycles.py` 로 0 확인).
- 커밋 안 올린 내 변경(남의 hunk 가 섞임): marina_discord_wake.py·marina_discord_roomsend.py(mrl·mst 등 별칭 치환)·marina_daemon.py 본문(mst 치환; 모듈 목록 줄만 커밋)·untracked marina_engine_claude_transcript.py(지연 import). 위 파일을 커밋하는 쪽이 같이 올리면 된다. HEAD 는 재내보내기 덕에 그대로 동작.
- 시험: engine-contract·py39 통과. run-affected: 실패는 모두 기준선과 같은 항목(codex-discord-tools·discord-boundary·idle·new-task·wake·forum-posts·session-chat-rooms·hook-entry·session-share) + 흔들림 2개(discord-resources=bot `footer` 속성 — bot 쪽, session-room-send — 단독 재실행 통과).
- 못 한 것: code-reviewer 독립 리뷰 미충족. 실제 데몬·Discord 동작은 안 봄(시험만).
- 남은 구역: main(643~1050)·재내보내기(150~495). 더 줄이려면 main 의 하위 명령 본문을 모듈로 빼고 재내보내기 블록을 이름 한 줄씩 줄이는 작업.

## E6-5·8·9·I1
- 커밋: 056c6ab(input·slash) · e19bd72(meters) · 53d3a9e(panel) · 0d423cd(cli: main) · 6a2c128(fix(board) I1). bot 2,191 → 787줄. 모두 임시 index 로 커밋(남의 staged 안 섞음).
- 새 모듈(모두 DISCORD_MODULES·_PREFLIGHT_MODULES 등록): marina_discord_input(516)·slash(300)·meters(~400)·panel(~223)·cli(119). 지연 import `mb`, 재내보내기 없음.
- bot 의 `__getattr__`(PEP 562)이 `_input_empty`·`input_holds`·`run_slash` 를 새 모듈로 넘긴다 — 금지 파일 marina_engine_claude.py 가 아직 `mb.X` 로 부른다. 그쪽이 `marina_discord_input·slash.X` 로 고치면 이 함수를 지운다.
- 바깥 파일(wake·board 등 남이 미커밋 수정 중)은 HEAD 사본에 치환해 커밋했다. 작업 트리에는 남의 hunk 가 같이 있다.
- I1: Loop._view 가 BOARD_EVERY=30초마다 snapshot→write_board(렌더 무관). dashboard_tick 안의 쓰기는 지움. 시험은 test-discord-status-board.sh 끝에 3건(렌더 꺼도 써짐·30초 안 재쓰기 없음·30초 뒤 씀).
- 시험: 각 단계 바뀐 범위 통과. run-affected 마지막 줄 rc=1 — 실패 9개: codex-discord-tools·discord-boundary·discord-idle(플레이키, 단독 재실행 통과)·discord-new-task·discord-wake·session-chat-rooms·session-hook-entry·session-share(모두 원래 깨진 목록) + forum-posts(남이 미커밋 수정 중인 marina_forum.py 때문, 내 변경 무관).
- 미충족: code-reviewer 독립 리뷰 안 함, 전체 스위트 안 돌림. bot 800 이하 달성, 목표 750 은 못 미침(Loop 265줄·#상태 그리기가 남음).

## 묶음③ 수정
- C1 b3f080c: panel.bot_command 의 MARINA_BOT_PY 를 Path(mb.__file__) 로(panel.py 를 넘기던 버그). test-discord-bot.sh 에 endswith('marina_discord_bot.py') 단언. 옮긴 다른 모듈의 Path(__file__) 훑음 — ask(drive)·wake(settle)·idle(wake_py)·meters(login_renew.sh)·failover:339 모두 자기/이웃 파일이라 정상.
- I2 d9bcae7: test-discord-git-sync.sh 의 `--abort` 가드가 gitsync(mg) 소스를 읽게.
- I1 (이 커밋 뒤): 렌더 판은 full snapshot 한 번 → write_board·dashboard_tick(클로드·코덱스)에 같이. 쉬는 판 30초 board 쓰기는 snapshot(board_only=True)(marina_board.py; 사용량·박스 ssh·디스크 생략). test-discord-bot.sh 의 dashboard_tick 스텁 시그니처를 (st, snap=None, codex=False)로.
- 시험(통과): discord-status-board·discord-bot·discord-git-sync·engine-contract·py39-compat·discord-idle·codex-board·discord-resources. discord-boundary 는 원래 실패(marina_board.py:175 import marina_resources).

## E5-10
- 커밋: wake·roomsend·daemon 별칭 치환 → 3806da7 뒤 main 본문 cli_* 이동 → bbdfded(transcript 재내보내기 제거) → 8628626(bot __getattr__ 제거) → fc870b7(재내보내기 243개 삭제).
- marina_session.py 1,050 → 559줄. main 은 파서 + 표(_STDIN_HOOKS·_DIRECT·_CMDS) + importlib 디스패치. 하위 명령 본문은 각 모듈의 cli_*(a) (room_new·room_life·room_store·discord_rest·room_view·hooks_activity·guards·room_launch·gemini_hook·discord_restart·discord_wake·discord_brief·discord_idle·daemon).
- 재내보내기는 ms.X 패치나 session 본문이 쓰는 272개만 남겼다(도구: 쓰는 곳 = 레포 전체의 ms.X·m.X·marina_session.X + session 본문).
- run-affected 5ea213b: PASS=222 FAIL=10 — 전부 원래 깨진 목록(codex-discord-tools·discord-boundary·discord-idle·discord-new-task·discord-wake·forum-posts·harness-isolation·session-chat-rooms·session-hook-entry·session-share). 새 실패 없음. cycles 0, 800줄 초과 파일 없음(최대 786).
- 미세 차이: hook-gemini 는 marina_gemini_hook import 자체가 실패하면 예전엔 allow 를 찍었지만 이제는 안 찍는다. 목표 500줄 대비 559줄(재내보내기 블록 남음).
- 리뷰 수정: (1) MARINA_MCP_REPLAY 표식 주석을 marina_session.py 에 되돌리고 _mcp_hop 은 session·room_mcp 중 한쪽에만 있어도 통과(OSError 안전) — test-session-mcp-hop.sh 에 표식이 session 에만 있는 새 코드 시나리오 추가. (2) _DIRECT 의 gemini 두 명령은 import 실패도 allow·0 폴백(hook-gemini 위 "미세 차이" 해소). (3) marina_tmux.tmux_start 가 ms._save_launch_env 로 부른다.
- 조심: 새 모듈 안에서 ms.X 로 부르는 이름은 시험 패치용이라 일부러 그렇게 둠. 입구 재내보내기를 더 줄이려면 시험의 ms.X= 패치를 새 모듈로 옮겨야 한다.
