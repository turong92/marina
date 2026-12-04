# T3b 메모 — 비-Claude 방 분기 일반화 (wake·idle·bot·mention·liveness)

## 바꾼 지점 (a: 일반화 / 제거)
- marina_discord_wake: `wake` 의 is_gemini 건너뛰기 삭제 · 살아 있는 방 전달 `is_codex`→`agent_mod` · `_deliver` 입력창 경로를 mod 로(selecting·input_empty·type_and_confirm·queued_count) · room_send 허용 목록 `agent_mod` · 제미나이 채널 본글의 멘션 봇 양보(`ignored:mention-bot`) 제외(스레드는 그대로).
- marina_mention: 헤드리스 `room_of·room_prompt·room_argv·run_room·_room_lock·handle_room`·`room` CLI 삭제. `post_as`(봇 명의 게시)만 남김. mention.ts: 제미나이 방 채널 글은 멘션 봇이 무시(wake 가 받는다).
- marina_discord_bot: `_room_busy`·`_ctx_percent`·`_session_transcript`·`_turn_in_progress`(transcript_full.jsonl)·셸 수 · 계정 순회(account_tick·`_row_account`·failover·restore·limit_revive·stuck 입력·`_pane_ask_one`·Compacting)에서 비-Claude 제외 · run_slash 의 입력창 판정을 mod 로.
- marina_discord_idle: `_verdict` 입력창·선택창 판정, `_work_stale`, 캐시 유지·컴팩트 제외를 `agent_mod` 로.
- marina_gemini: codex 와 같은 이름 추가 — rollout_of(=transcript_of)·pane_busy·input_empty·selecting·queued_count(0)·type_and_confirm·unanswered_mid. marina_codex: `unanswered_from(rec, ids)` 분리(제미나이 재사용), `deliver_missed` 가 mod 의 type_and_confirm 사용.
- plugin/scripts/marina_liveness.py: ps comm 에 `agy` 추가.

## 그대로 둔 지점 (b: 코덱스·제미나이 고유)
`codex_error_tick`, `account_tick` 의 코덱스 라벨, `_row_account` 코덱스 플래그(`"codex"` 열), marina_codex_terms.
marina_agent_events.py: 제미나이 훅이 이 저널을 안 쓴다(grep 0) — VALID_SOURCES 에 gemini 를 넣지 않았다(쓸 곳이 생기면).

## 판단·가정
- 계정 전환: 제미나이 방의 account-running="gemini" 는 계정이 아니라서 account_tick·`_row_account`·failover·restore·revive 가 건너뛴다. Claude 계정 전환이 제미나이 방을 재시작하지 않는다.
- 제미나이는 대기 목록 화면을 모른다(실측 못 함) — 바쁠 때 넣은 글은 입력창이 비면(접수) 확인하고 `queued_count`=0. 실 agy 에서 바쁠 때 넣기·`selecting`(권한 창) 실측 필요.

## 테스트
`bash plugin/tests/test-gemini-room.sh`(재작성: 입력창 전달·바쁨·room-send·start --all) 외 gemini-session/tui/hooks, codex-deliver/status/board/room-new/hooks, discord-idle(+stale), forum-wake, mention-bots, account-*, liveness, py39 통과.
HEAD 에서도 실패하는 것(무관): test-codex-discord-tools(첨부 reply_to), test-discord-wake(tmux 명령 길이 한도 문구), test-session-hook-entry, test-discord-boundary.
미실행: 전체 스위트, test-gemini-usage, mention.ts 단위 테스트(없음).
