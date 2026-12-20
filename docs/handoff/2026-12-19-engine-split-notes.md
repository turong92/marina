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
