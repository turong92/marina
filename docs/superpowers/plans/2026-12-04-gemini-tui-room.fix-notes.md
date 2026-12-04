# 제미나이 TUI 방 — 리뷰 지적 반영 메모

- C1 고침 — 헤드리스 기록 wake·_deliver 가 `ms._promote_headless` 로 승격(marina_discord_wake.py wake()/_deliver 앞부분). 회귀: test-gemini-room.sh 6·6b.
- I1 고침 — `inbound_pairs` 신설(marina_gemini.py), marina_session.inbound_pairs 가 transcript_full.jsonl 이면 위임, marina_codex._default_reply_to 가 agent_mod 사용(코덱스는 mod 가 같아 동작 불변).
- I2 일부 — plugin-gemini/hooks.json PreToolUse matcher 를 `run_command` 로 좁힘. hooks.md 에 "방 밖에서 중립으로 두는" 별도 수단 없음(PreToolUse 는 decision 필수, 입구가 방 밖이면 allow 를 낸다). 설치 전 실측 필요: 방 밖 agy 에서 전역 플러그인이 run_command 에 allow 를 내도 사용자의 권한 확인을 건너뛰지 않는지.
- I3 고침 — QUEUED 문구로 queued_count, 넣기 전후 비교, `_bottom` 이 대기열 줄을 빼고 바닥 3줄 판정, 루프 안 sessionId 재조회(marina_gemini.py type_and_confirm). 회귀: test-gemini-tui.sh(HEAD 에서 6건 실패 확인). 한계: transcript 가 끝까지 없는 방은 1초 뒤 입력창이 비면 접수로 본다. 실 agy 의 esc to cancel 과 대기열 줄 배치는 실측 못 함 → T4 e2e 에서 확인.
- I4 고침 — `room_token_file`(marina_mention.token_file("gemini") 우선, 없으면 프로젝트 토큰)로 방 .env 를 @제미나이 봇에 연결(marina_session _cmd_new_gemini·_promote_headless), `relink_token` 이 token 인자로 재시작 때 되돌리지 않음. 새 비밀 파일 없음.
- I5 고침 — marina_gemini_hook._pre_invocation 이 invocationNum 0 에서 stateDir/turn-at 기록, wake 의 interrupted 가 제미나이는 agent_mod.unanswered_mid 사용(Claude 는 ms.unanswered 그대로). resume_unanswered 는 이미 agent_mod 지원.
- M6 고침 — test-gemini-hooks.sh 의 rm 두 곳 `${VAR:?}` 꼴.
- M7 고침 — test-gemini-session.sh 에 MARINA_AGY_BRAIN 임시 폴더 격리.
- 나머지 Minor — 요청대로 고치지 않음(M11 `_taken_sids` 미사용 포함).
- 못 고친 지적 0건(I2 는 코드 범위까지만, 실측은 금지라 미룸).

인계: 진입점 marina_gemini.py(type_and_confirm)·marina_discord_wake.py(wake). 테스트 `bash plugin/tests/test-gemini-{hooks,usage,session,room,tui}.sh`, 코덱스 확인 test-codex-{deliver,hooks,status}·test-discord-{codex-turn-error,idle}·test-py39-compat 모두 PASS. 전체 스위트는 안 돌림.
