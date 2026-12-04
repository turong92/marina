# 진행 — gemini-tui 제미나이(agy) 대화형 방 1차 (Task 1~3)
상태: 막힘 (T1~T3 끝·리뷰 통과·끝 검사 완료 — T4 e2e 와 I2 실측이 형 결정 대기)
리드: lead (2026-12-04~) · 앞 리드: 없음
넘겨받기: 지휘 세션 메시지(계획 docs/superpowers/plans/2026-12-04-gemini-tui-room.md) · 시작 HEAD 3084704

## 작업
| 키 | 내용 | 상태 | 리뷰 | 커밋 |
|---|---|---|---|---|
| T1 | marina_gemini.py — 띄우기·화면·기록(기존 사용량 모듈에 덧붙임) | 끝 | 1회(Critical 1·Important 5·Minor 11) → 수정 37d260e·f0b0731 → 확인 리뷰 통과 | 0eff83e |
| T2 | 전역 agy 플러그인 plugin-gemini + marina_gemini_hook.py | 끝 | 1회(Critical 1·Important 5·Minor 11) → 수정 37d260e·f0b0731 → 확인 리뷰 통과 | 5423f68 |
| T3a | agent_mod + marina_session 분기(new/start/restart/attach/stop/_hook_target) | 끝 | 1회(Critical 1·Important 5·Minor 11) → 수정 37d260e·f0b0731 → 확인 리뷰 통과 | f54ba2e |
| T3b | wake·idle·bot·mention·liveness·agent_events 분기 + test-gemini-room.sh 재작성 | 끝 | 1회(Critical 1·Important 5·Minor 11) → 수정 37d260e·f0b0731 → 확인 리뷰 통과 | 435ddd1 |
| T4 | 실제 e2e | 안 함(형 허락 필요) | | |

순서: T1 → T2 → T3a → T3b (T2·T3 가 T1 모듈을 쓰므로 차례로). 리뷰는 T1~T3 묶음 끝에 한 번.

## 바꾼 is_codex 지점
- T3a(marina_session.py): agent_mod 로 9곳 — _is_dev_room·session_launch·tmux_start·_hook_prompt·_remember_share·nudge_unanswered·resume_unanswered·cmd_start 3곳. 코덱스 고유로 둔 곳·이유는 T3a-notes.md
- T3b: 약 24곳(wake 6·bot 14·idle 4) + mention 헤드리스 삭제·mention.ts 1곳 + liveness 1. 계정 전환은 제미나이 방 제외. agent_events 미변경. 자세히는 T3b-notes.md

## 지금 하는 일
2026-12-04 끝. 모든 역할 종료, 남은 백그라운드 셸 없음

## 정해야 할 것
1. T4 실제 e2e — 전역 agy 플러그인 설치(`agy plugin install plugin-gemini`)·marina 캐시 설치·데몬 재시작이 필요하다.
   - (추천) 형 허락 뒤 시험 방 하나로 e2e: 실제 경로 검증 없이 기존 제미나이 방(pixel-game/gemini)이 새 코드로 넘어가면 위험하다.
   - 배포 미루고 브랜치에 둠.

2. I2 — 전역 플러그인 PreToolUse 가 방 밖 agy(gemini-run 읽기 전용 훅 marina-readonly)와 충돌할 수 있다. 결정 병합 규칙이 문서에 없다.
   - (추천) 플러그인 설치 전 격리된 GEMINI_CLI_HOME 에서 두 훅을 같이 켜 실측 — 읽기 전용이 깨지면 설치하지 않는다.
   - 실측 없이 matcher 를 run_command 로 좁힌 채 설치.

3. I3 남은 위험(확인 리뷰) — transcript 가 있는 바쁜 방에서 대기열 화면이 가정과 다르면 8초 뒤 실패로 보고 다음 wake 에 같은 글이 또 들어간다(유실 대신 중복을 고름). T4 실측에서 대기열 화면 배치 확인 필요.

## Minor 남음
M1·M2·M3·M4·M5·M8·M9·M10·M11(review.md) + 확인 리뷰: room_token_file 안 안 쓰는 import sys.

## 범위 밖에서 본 것
- test-discord-boundary 실패는 기존 결함: marina_discord_bot.py:631 import marina_resources (c0507cb, 이 브랜치 시작 전). 이번 작업과 무관.
- T2 install_plugin() 은 작성만, 부르는 곳 없음(MARINA_AGY_PLUGIN_INSTALL=1 일 때만 동작). 설치 경로 연결은 형 허락 뒤.
- test-session-hook-entry 는 KeyError command 로 실패 — 시작 HEAD 에서도 같음(기존).
- test-codex-discord-tools·test-discord-wake 도 시작 HEAD 에서 실패(기존, tmux 명령 길이 문구).
- 훅 deny 가 --dangerously-skip-permissions 아래서 먹히는지·MCP 도구 이름·USER_INPUT 채널 태그 모양은 실측 미확인(T4 에서 확인).
## 끝 검사
`bash plugin/tests/run-affected.sh --all` 1회 → `PASS=433 FAIL=7 (선택 440개)`. 실패 7개는 모두 시작 HEAD 3084704 에서도 실패하는 기존 결함: test-codex-discord-tools·test-discord-wake·test-session-hook-entry·test-discord-boundary(c0507cb)·test-runtime-boundary(406f488 marina_stack_idle)·test-harness-isolation(b15662d harness.sh:39 MARINA_REMOTE_PROBE)·test-session-share(3084704 임시 워크트리에서 같은 "자료실 글은 알림 없음" 실패 확인). 이번 범위 회귀 0.
