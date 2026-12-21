# route-codex 인계 메모

## R1a (ask·renew·room_new)
- 건드림: plugin-discord/scripts/marina_discord_ask.py(route_ask·_route_answer·_route_stale·_spawn_route_codex), marina_discord_renew.py(호출부 1줄: first=text, sid=new_sid, mid=ids[-1]), marina_room_new.py(first=first, sid·mid 는 ""), plugin/tests/test-session-renew.sh(8b·8b-1·14 블록).
- 파일 약속(상태 폴더): route-ask-first.txt(0600, 지시 원문 — 머리말은 R1b 가 붙임), route-ask.json(카드; 게시 성공 뒤 sid·mid·ts 추가), route-ask.claim('예' 이긴 쪽이 rename 한 route-ask.json — sid·mid·ts 키).
- '예' 흐름: rename 성공자만 진행 → room-event route-ask yes → 카드 PATCH → 유효성(_route_stale: 원문·codex-task.json·sid·stopped-at<=ts) → 통과 시 `marina session route-codex <ref>` 스폰, 실패 시 claim·first 지움.
- R1b 가 알아야 할 것: route-codex 서브명령이 아직 없다(스폰하면 지금은 그냥 실패). claim·first 는 R1b 가 읽고 성공/실패 뒤 지울 것(스폰 성공 경로에선 R1a 가 안 지움). claim.mid 는 새 방 첫 기동에선 "" , sid 도 "" 라 sid 검사는 건너뜀.
- 조심: _route_answer 시그니처는 시험이 8인자로 직접 부른다(rec 는 안에서 channelId 로 찾음). 예 이후 _route_stale 은 swap 시작 때 R1b 가 방 잠금 안에서 다시 확인하는 게 안전(R1a 는 TOCTOU 구간 있음).
- 시험: bash plugin/tests/test-session-renew.sh · bash plugin/tests/test-py39-compat.sh (둘 다 PASS).

## R1b (swap·서브명령·hub)
- 건드림: marina_route_codex.py(새, 137줄: swap_to_codex·codex_full·restore_claude·cli_route_codex), marina_session.py(route-codex 서브명령+표), marina_engine.py(hub_engine), hub 3곳(marina_discord_rest 포럼·marina_forum 태그·marina_room_tools 자료실), test-session-renew.sh 15번 블록.
- 진입점: `marina session route-codex <ref>` → swap_to_codex. 반환 swapped|stale|busy|codex-full|fell-back|failed. 방 잠금 안에서 _route_stale 재확인 → codex_full(ROUTE_BUSY_PCT=90, None 은 시도) → 표식 → rec.engine="codex"·codexAccount·sessionId/forkedFrom/rollout 비움 → tmux_stop → mrl.cmd_start(first=HEADER+원문).
- R1c 용: 표식 `codex-task.json` = {at, mid, back:{sessionId, forkedFrom}}. 클로드로 되돌릴 함수 = `marina_route_codex.restore_claude(sd)`(engine·codexAccount·rollout 지우고 back 으로 sessionId·forkedFrom 복원, 표식 삭제) — 실패 되돌림도 같은 함수. end_if_new 는 이걸 부르고 tmux_stop 은 호출부가.
- 조심: 실패 되돌림은 cmd_start(ref, first=RESUME_LINE) 로 옛 대화 resume(세션 id 복원 뒤). boot_check 막는 화면은 cmd_start 가 성공으로 돌려주면 못 잡는다(안 봄). pastSessions 는 안 건드림. 시험 하네스가 고정 임시 폴더(/var/folders/.../marina-test-home/test-session-renew)를 써서 같은 시험을 동시에 돌리면 서로 깨진다(플레이키 원인).
- 시험: bash plugin/tests/test-session-renew.sh · test-engine-contract.sh · test-codex-deliver.sh · test-py39-compat.sh.

## R1c (되돌림·wake 연결)
- 건드림: marina_route_codex.py(claude_view·_ended·end_if_new, STALE_S=24h), marina_discord_wake.py(wake() 의 tmux_alive 가르기 앞 2줄: import + rec=end_if_new), test-session-renew.sh 16번 블록(⑦).
- 흐름: 표식(codex-task.json) 있고 message 가 숫자면 방 잠금(20초) 안에서 `mr._decide(claude_view(rec), [글], awake=True, dc)` — 빈 값=새 지시면 tmux_stop(코덱스)→restore_claude→room-event route-codex-end→새 rec 반환, wake 는 tmux 가 죽었으니 기존 _wake_locked→_renew_locked(route) 로 흐른다. 같은 세션 사유(답장·스레드·턴 도는 중·일하는 중 글)는 코덱스가 받음. 예외·잠금 못 잡음·message 없음은 되돌리지 않음. 표식 24h↑는 판정 없이 되돌림. engine=codex·kind≠codex·표식 없음은 tmux_stop+restore_claude(자가 치유).
- §7 가정 확인(코드로): ① 맞다 — 코덱스 hooks 에 Stop→hook-stop(marina_hooks_stop._clear_locked 가 stopped-at 씀, 엔진 공통)·UserPromptSubmit→hook-prompt(turn-at 씀, DISCORD_STATE_DIR 로 방 찾음), 코덱스 hook_target 은 is_room=engine_name 이라 engine:"codex" 방도 잡힌다. ② 맞다 — bot.ts MessageCreate 가 모든 글에 `wake --channel…` 을 부르고 alive 면 "alive" 로 끝난다(wake() 가 켜진 방도 탄다).
- 조심: 판정이 코덱스가 쓴 sessionId 를 보지만 _live_sid 가 비어 있지 않기만 하면 되고 forkedFrom 은 swap 이 비운다. 낡은 표식(24h)은 message 가 없는 훑기에서도 되돌린다(판정이 필요 없어서); 새 지시 판정만 숫자 message 가 있어야 돈다. 못 본 것: 실제 코덱스·실제 봇 e2e(qa 몫). test-discord-wake 는 HEAD 와 같은 1줄만 실패("깨운 세션의 PATH…", 기존).

## 리뷰 반영 (R1 리뷰 Important 4건) — 전부 marina_route_codex.py, 시험은 test-session-renew.sh 17번 블록
- I1: `_ended` 가 restore_claude 앞에서 `mw._raise_base(rec, woke.delivered)` — 코덱스 동안 받은 글이 기준에 올라 복귀한 클로드가 다시 안 읽는다.
- I2: end_if_new 가 잠금 안에서 `ms.find_session(ref)` 로 rec 를 다시 읽고 healing 도 거기서 다시 계산(`_healing`). 돌려주는 rec 도 새 것. (m3 같이: `_decide` awake 를 `ms.tmux_alive(rec.tmux)` 로.)
- I3: `_start(ref, sd, first)` 가 `ms.start_with_launch_env` 를 부른다(renew·wake 와 같은 길). 시험은 ms.cmd_start 도 가짜로 갈아 끼운다(ms 가 mrl.cmd_start 를 import 해 둬서).
- I4: 잠금 못 잡음 → cleanup + LOCK_NOTICE 알림("busy"), claim 읽기 실패 → cleanup, `_dc` 예외 → 로그+cleanup+"failed". say 는 예외를 삼키고 로그. find_session 실패는 rec 가 없어 알릴 곳이 없다(그대로 예외).
- 시험: test-session-renew·py39-compat·codex-deliver PASS, test-discord-wake 는 기존 1줄("깨운 세션의 PATH…")만 실패. 안 돌린 것: 전체 스위트, 실제 코덱스·봇 e2e.
