# T1~T3 리뷰 1회차 (code-reviewer, 범위 3084704..435ddd1) — 리드가 리뷰어 응답을 옮겨 적음
Critical 1 · Important 5 · Minor 11

## Critical
### C1. 옛 헤드리스 제미나이 방이 wake·room-send 에서 승격되지 않아 배포 뒤 그 채널 글이 조용히 버려진다
- 위치: marina_discord_wake.py:231-232(allow_list), :241-243(상태 폴더 검사), _deliver 의 sd.is_dir() 검사(:540 부근), marina_session.py:6283-6301 _promote_headless — cmd_start 에서만 부른다
- 왜: 옛 기록(3084704:5955)엔 tmux·stateDir 키가 없다 → allow_list 가 access.json 을 못 읽고 None → wake 는 "ignored:not-allowed". 같은 범위에서 mention.ts:53 이 그 채널 글을 무시하게 바뀌고 handle_room 도 지워져, 수동 session start 전까지 채널이 반응·알림 없이 멈춘다. 계획의 "처음 start/wake 때 채운다" 중 wake 쪽이 빠졌고 테스트도 새 방만 본다.
- 고칠 방향: wake 의 allow_list 앞과 _deliver 의 상태 폴더 검사 앞에서 ms._promote_headless(rec) 를 부르고 SessionError 는 failed: 로. 헤드리스 기록 하나로 wake 하는 테스트.

## Important
### I1. 제미나이 방에서 reply_to 기본값과 받은 지시 목록이 늘 비어 있다
- 위치: marina_codex.py:591-595 _default_reply_to(코덱스 rollout_of·inbound_ids 직접 호출), marina_session.py:2917-2919 inbound_pairs(rollout- 이름만 따로, 나머지는 Claude 형식)
- 왜: reply_to 를 빼면 replied.json·close_instruction·complete_post 가 안 돌고 nudge_unanswered 가 최대 3번 재촉. inbound_messages(transcript_full.jsonl) 늘 [] → hook_stop(:3424) 반응 정리, interrupt(bot:1554) 대상 mid, wake.base_id(:103) 깨짐. T3a 메모 :20 숙제가 빠짐.
- 고칠 방향: _default_reply_to 는 agent_mod(rec) 의 함수를, inbound_pairs 에 transcript_full 경우 추가.

### I2. 전역 플러그인 PreToolUse(matcher "*")가 방 밖 모든 agy 실행에 allow 를 낸다(추측)
- 위치: plugin-gemini/hooks.json:10, bin/marina-agy:13-19, marina_gemini_hook.py:33-35
- 왜: agy 문서 hooks.md:214 — "allow" 는 도구 자동 허용(중립 아님). :58 여러 훅은 "merged and executed sequentially", 충돌 시 승자 미기재. 이 맥 전역 ~/.gemini/config/hooks.json 의 marina-readonly 훅이 "*" 로 deny 를 내 gemini-run 읽기 전용을 보장 → 나중 결정이 이기면 플러그인 설치 순간 읽기 전용이 깨진다. 확인 모드 agy 의 권한 창도 안 뜰 수 있다. 실측 안 함.
- 고칠 방향: 설치 전 실측. 최소한 matcher 를 run_command 로 좁힌다.

### I3. 바쁠 때 넣은 글의 접수 판정이 실측된 대기열 화면을 안 본다(추측)
- 위치: marina_gemini.py:340-341(queued_count 늘 0), :348-375(type_and_confirm), :181-188(바닥 3줄만)
- 왜: 스펙 4.9 — 바쁠 때 `▸ … (alt+m to send immediately)`, `Press up to edit queued messages`.
  (a) 거짓 실패→중복: 대기열 문구가 esc to cancel 을 바닥 3줄 밖으로 밀면 쉼·바쁨 둘 다 거짓 → 8초 뒤 False, ⚠️·delivered 미기록 → 다음 wake 에 또 들어감.
  (b) 거짓 성공→유실: 붙여넣기가 씹혀 입력창이 비어도 1초 뒤 True → delivered 기록, 다시 안 보냄.
  부수: 루프가 처음 받은 rec 만 봐서 새 방 첫 글이면 SessionStart 훅이 나중 쓴 sessionId 를 못 보고 transcript 표식 확인이 끝까지 꺼짐.
- 고칠 방향: ▸ 줄 수로 대기열을 세고 넣기 전후 비교. 루프 안에서 sessionId 다시 읽기. T4 에서 실측.

### I4. 제미나이 방의 답이 @제미나이 봇이 아니라 기본 봇 이름으로 나간다
- 위치: marina_session.py _cmd_new_gemini(5955~)·_promote_headless(:6293) — token_file(cfg, project), marina_codex.discord_tool — 방 .env 토큰
- 왜: 계획 :87 "방 기록 botToken 으로 discord_tool 이 고른다". 범위 안 botToken git grep 0건.
- 고칠 방향: 방 기록에 botToken(또는 방 .env 를 제미나이 봇 토큰으로) 두고 discord_tool 이 그걸 쓰게.

### I5. 제미나이 방은 turn-at 을 안 써 재부팅·충돌 뒤 하던 턴을 이어받지 못한다
- 위치: marina_gemini_hook.py:50-67, marina_discord_wake.py:673-686, marina_session.py:2109-2118
- 왜: Claude·코덱스는 _hook_prompt(:2205)에서 turn-at 을 쓰는데 제미나이는 안 씀 → interrupted·resume_unanswered·bot:925 충돌 복구가 제미나이 방을 건너뜀. interrupted 는 Claude 전용 ms.unanswered 를 부름. 부수(추측): idle._transcript_last_ts 가 user/assistant 줄만 읽어 제미나이 방에선 0.
- 고칠 방향: PreInvocation(invocationNum 0)에서 turn-at 을 쓰고 interrupted 는 agent_mod(rec).unanswered_mid 를.

## Minor (고치지 않고 모음 — 단 M6·M7 은 작업공간 규칙·계획 Global Constraints 위반이라 이번에 같이 고침)
- M1 marina_gemini.py:336-337 selecting() 이 화면 전체에서 신뢰 문구를 찾는다 → 위에 남아 있으면 room-send·쉰 방 내리기(idle._verdict:161) 막힘(추측). 쉼·바쁨이 보이면 False.
- M2 marina_discord_bot.py:4223 run_slash Enter 재시도 캡처에 -e 가 남음(:4216 은 뺌) → input_holds_text 거짓, 1번만 재시도.
- M3 marina_discord_wake.py:233 제미나이 본채널은 멘션 봇 검사를 통째로 건너뜀 → @클로드/@코덱스 글에 둘 다 답.
- M4 marina_discord_bot.py:1850-1853·account_cmd 제미나이 방에서 /account → 쓸모없는 재시작·틀린 안내.
- M5 marina_gemini.py:190-199 빈 입력창 placeholder 면 늘 "글 있음"(추측, 실측 필요).
- M6 plugin/tests/test-gemini-hooks.sh:169·:181 rm -f "$MARK"·"$SH_HOME/bin/…" — rm 맨 변수(작업공간 Do Not). ${VAR:?} 꼴로.
- M7 plugin/tests/test-gemini-session.sh MARINA_AGY_BRAIN 을 덮지 않아 실제 ~/.gemini/.../brain 을 읽을 수 있음(읽기만).
- M8 marina_session.py:3197-3199 _PREFLIGHT_MODULES 에 marina_gemini·marina_gemini_hook 없음 → 자동 업데이트 3.9 사전 검사가 못 잡음.
- M9 marina_gemini.py:159-160 resume+첫 글 때마다 GEMINI_RULES 중복. --gemini 도움말(:6560) 옛 설명, room-send 도움말(:6584) 제미나이 빠짐.
- M10 marina_discord_bot.py:99-101 _row_account 가 #상태에서 제미나이 방을 A 로 표시.
- M11 marina_gemini.py:344-345 _taken_sids 미사용.

## 정상 확인(리뷰어)
코덱스 경로 같은 함수·인자, Claude 경로 변화 없음(계정 순회·failover·revive·stuck·pane_ask·keep_tick 은 제미나이 방 제외, restart --all 은 cmd_start 로 처리), 방 밖 agy 래퍼·MCP [] ·install_plugin 무동작, PreToolUse 실패 시 allow·맨 변수 rm deny, hooks.json 상대경로 정상, py3.9 표기 문제 없음.
