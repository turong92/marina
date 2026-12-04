# T3a 인계 메모 — marina_session 분기 일반화 + 제미나이 tmux 방

파일: `plugin-discord/scripts/marina_session.py`(전부), `plugin/tests/test-gemini-session.sh`(새). 진입점: `agent_mod(rec)`·`_agent_argv`·`_agent_env`(is_gemini 바로 아래), `_cmd_new_gemini`, `_promote_headless`·`cmd_start`.
테스트: `bash plugin/tests/test-gemini-session.sh` (+ test-codex-room-new·codex-hooks·codex-deliver·gemini-tui·gemini-hooks·py39-compat·session-new·lifecycle·tmux·nudge-unanswered·safe-restart·adopt·room-send 통과). 안 돌림: 전체 스위트.
`test-session-hook-entry` 는 HEAD 에서도 실패(KeyError 'command', 이번 변경과 무관). 옛 `test-gemini-room.sh` 는 헤드리스 가정이라 이제 깨진다 — T3b 가 재작성.

## 분기 지점 (is_codex → ...)
(a) agent_mod 로 바꿈
- `_is_dev_room`: 코덱스·제미나이 둘 다 워크트리 방(별칭 자리 있음)
- `session_launch`: 엔진 모듈 argv(`_agent_argv` = `<KIND>_argv`)
- `tmux_start`(boot 확인·꺼짐 안내): argv[0] 가 codex/agy 면 모듈 boot_check — 제미나이 문구 "제미나이가 '…' 창에서 멈춰 있어"
- 슬래시 명령 훅(`hook_prompt` 쪽 `agent_mod(s)`): 비-Claude 방은 슬래시 없음
- `share_file` 끝의 `_remember_share`: Claude 방만
- `nudge_unanswered`·`resume_unanswered`: `agent_mod` + 모듈에 `unanswered_mid` 가 없으면(제미나이) 아무것도 안 함 — **T3b: marina_gemini 에 `unanswered_mid`·`rollout_of`(=transcript_of 별칭) 필요**
- `cmd_start`: 상태 폴더 정리·adopt 건너뜀·env(`_agent_env`)·account(`codexAccount`/제미나이는 "gemini")
(b) 그대로(코덱스 고유 또는 제미나이 대응 없음)
- `ensure_forum`·`_forum tag holder`(3574 근처)·`preflight` 카테고리·`share_file` 자료실·`ensure_codex_*`·`codex_panel_projects`·`_archive_holder`: chat-bot 카테고리·codex 설정(제미나이는 프로젝트 카테고리를 쓰므로 일부러 안 바꿈)
- `chat_tool`·`chat_tools_for`: 코덱스 DISCORD_TOOLS 를 서버가 직접 서빙. 제미나이는 `marina_gemini_hook.mcp` 가 같은 도구를 따로 붙이므로 여기 넣으면 중복
- `_hook_target`: `is_codex_payload`(Claude 훅 경로)·제미나이 훅은 marina_gemini_hook 이 자기 방을 찾음
- `_turn_from_terminal`(rollout- 이름)·`inbound_pairs`(rollout- 이름)·`adopt_after_start`(rollout 탐색): 코덱스 rollout 고유. 제미나이는 SessionStart 훅이 sid 를 적음 — T3b 에서 제미나이 transcript 대응이 필요하면 추가
- `hook-codex-start` CLI·`preflight(codex=True)` 의 auth.json 검사

## 제미나이 방 동작
- `new --gemini`: preflight(gemini=True: agy·tmux 확인) → 워크트리 → 프로젝트 카테고리 채널 → 상태 폴더 → tmux agy(`gemini_argv`/`gemini_env`, boot_check) → 기록(tmux·stateDir 포함) → @제미나이 봇 이름으로 첫 안내. 실패 시 상태 폴더·채널 되돌림(코덱스와 같음). `--gemini` 는 아직 @제미나이 봇 토큰이 있어야 한다(옛 조건 유지).
- `is_gemini` 는 남겼다(종류 판정). "tmux 없음" 뜻과 start/attach/stop/restart --all 의 제미나이 건너뛰기는 지웠다. attach·stop 은 tmux 이름이 없는 옛 기록만 안내 에러.
- 헤드리스 기록 승격: `_promote_headless` 가 cmd_start 시작에서(start·start --all) 상태 폴더를 만들고 기록에 tmux·stateDir 를 채운다.

## T3b 가 알아야 할 것
- 아직 `ms.is_gemini` 를 쓰는 곳: `marina_discord_wake.py:222`(깨우기 건너뜀 — 이제 제대로 깨워야 함), `marina_mention.py:587`(room_of)·`handle_room`(헤드리스 경로, 지울 것). 이 둘은 이번에 손대지 않았다.
- tmux_start 는 제미나이에 `account="gemini"` 를 넘겨 account-running 에 "gemini" 가 적힌다(ACCOUNT_LAST 는 안 씀). 봇의 계정 전환·usable 검사(`marina_discord_bot` 3832 근처)가 제미나이를 걸러야 하는지 T3b 에서 확인.
- 방 기록에 `botToken` 키는 쓰지 않았다(답을 제미나이 봇 이름으로 보내는 건 T3b).
- 다른 파일의 `load_sessions()` 루프(wake·idle·bot 의 순회)는 안 훑었다 — T3b 몫. marina_session 안 순회(ls·teardown·has_live_session·lock-all 등)는 tmux 이름만 보므로 제미나이 방에도 그대로 맞다.
- 미완료: `restart`/`restart --all`(marina_discord_bot.safe_restart·force_restart)이 제미나이 방을 깰 때 쓰는 경로는 확인 못 함(session_launch 를 타면 맞게 뜬다).
