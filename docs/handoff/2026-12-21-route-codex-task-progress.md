# 진행 — route-codex '코덱스로 할까?' 예 = 그 지시 하나만 코덱스 세션으로
상태: 끝
리드: lead2 (2026-12-21 13:35~) · 앞 리드: lead (R1a 중 세션 끊김, developer abd92a7e 11:43 이후 멈춤)
넘겨받기: 지휘 세션 메시지(형 결정 2026-12-21: '예' = 그 지시 하나만 코덱스, 방 kind 그대로) · 시작 HEAD 7bcc52d

## 기준
- 배경: docs/handoff/2026-12-20-session-routing-notes.md 'B3' 절, 2026-12-18-session-per-task-spec.md
- 원칙: 엔진 모듈은 입출력만, 판단은 공통 한 벌. 파일 800줄 이하. py3.9. 시험 상한 꽉 참 → 기존 시험 파일에 합침.
- 이미 깨진 시험 12개: codex-discord-tools·compose-yaml-io·discord-boundary·discord-idle·discord-new-task·discord-wake·forum-posts·harness-isolation·runtime-boundary·session-chat-rooms·session-hook-entry·session-share
- 로컬 커밋까지. push·배포·봇 재시작 금지.

## 작업
| 키 | 내용 | 상태 | 리뷰 | 커밋 |
|---|---|---|---|---|
| S1 | 설계 docs/handoff/2026-12-21-route-codex-task-spec.md (78줄) | 끝 | 해당 없음(문서) | — |
| R1a | route_ask 원문·sid·ts 기록 + _route_answer claim·유효성·스폰 | 끝 | 1차 I4·m8 → 확인 닫힘(e38ffe9) | ae65b3b |
| R1b | marina_route_codex.swap_to_codex·사용량·실패 되돌림·route-codex 서브명령·hub_engine | 끝 | 1차 I4·m8 → 확인 닫힘(e38ffe9) | f80987b |
| R1d | 리뷰 반영 I1~I4·m3 | 끝 | 확인 리뷰 닫힘, Minor 1 | e38ffe9 |
| R1c | end_if_new·claude_view·wake() 연결·낡은 표식 | 끝 | 1차 I4·m8 → 확인 닫힘(e38ffe9) | c9ec3d0 |

## 지금 하는 일
15:1x 끝. 실제 방 e2e(qa, 맥미니 시험 방·코덱스 계정 로그인 필요)는 배포 뒤 몫 — 안 함.

## 정해야 할 것
(설계 1~4 는 형 13:32 "다 해"로 추천 (a) 확정)
5. 배포: (a) 이 방만 먼저 배포 후 시험 방에서 카드 '예' 실제 확인 (추천 — 시험은 cmd_start 가짜라 실제 코덱스 기동·boot_check 를 못 봄) (b) 전체 배포 (c) 보류
1. '예' 때 클로드 세션: (a) 바로 멈춘다 (추천)
2. 코덱스 사용량 못 읽을 때: (a) 일단 넘겨 보고 실패하면 클로드 복귀 (추천)
3. 클로드로 돌아오는 때: (a) 다음 새 지시 때 규칙 표 그대로 (추천)
4. 전환 중 진행 글 포럼: (a) 원래 프로젝트 포럼 (추천)

## 범위 밖에서 본 것
- 같은 워크트리에 다른 작업(모도리 board.json 추정)의 미커밋 변경: marina_board.py·lib/harness.sh·test-discord-status-board.sh — 우리 커밋에서 뺌. 시험 하네스가 고정 임시 폴더를 써서 동시에 돌리면 서로 깨짐(재시도 통과).
## 끝 검사
리드 1회 15:1x HEAD e38ffe9(+워킹트리의 남의 미커밋 board 변경 포함): `HEAVY_FULL=1 bash plugin/tests/run-affected.sh --all` → `PASS=414 FAIL=12 (선택 426개)` — 실패 12 = 기준 목록과 같음, 새 실패 0.

## 남은 Minor(안 고침)
- route_codex.py:79 find_session 이 try 밖 — 방이 사라지면 알림 없이 죽고 claim 남음
- m1 기동 실패 되돌림 때 클로드 jsonl 이 아직 없으면 원문 빠진 새 대화 · m2 자가 치유 back 비어 sessionId 에 코덱스 sid 남음 · m4 훑기(message 없음)는 판정 없이 코덱스 유지 · m5 first="" 면 원문 없는 카드, write→chmod 사이 0644 · m6 한도 오류로 턴이 끝나면 stopped-at>ts 라 '예'가 "이미 끝났어"로 거절될 수 있음(추측, 실제 확인 필요) · m7 ts 가 게시 뒤·코덱스 sid 가 pastSessions 에 안 남음(설계와 차이) · m8 시험 16번이 _wake_locked 를 가짜로 바꿔 복귀 후 _renew_locked(route) 흐름은 시험 안 함
