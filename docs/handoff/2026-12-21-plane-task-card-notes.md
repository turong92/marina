# 인계 — Plane 지시 카드(P1)
- 파일: plugin-discord/scripts/marina_discord_renew.py(new-session ev 에 `ch`·`text` 만 추가) · plugin/scripts/marina_plane.py(create_issue `parent=`) · plugin/scripts/marina_plane_sync.py(진입점 `_new_session`, `_target`, `_pr_of`; `_consume_events` 가 cfg·recs 를 더 받음) · plugin/tests/lib/fake_plane.py(parent 기록) · plugin/tests/lib/plane_cards.py(cards 시험 본문) · plugin/tests/test-plane.sh(섹션 cards 추가, 755줄) · plugin/tests/test-session-renew.sh(text·ch 단언 한 줄).
- state.json 새 필드: link(방 카드)에 `cards: {sid: {issueId, projectId, pushed}}`, `current: sid`. 줄이 안 오는 방은 이 키가 없어 지금 동작 그대로.
- 시험: `bash plugin/tests/test-plane.sh [cards]` · `bash plugin/tests/test-py39-compat.sh` · `bash plugin/tests/test-session-renew.sh`.
- parent 확인: Plane v1.5.2 apps/api/plane/api/serializers/issue.py 에 `parent` 필드(검증 161~167행, fields 387행) 있음 → 보냄. 실제 Plane 에는 안 써 봄(P2 qa 가 확인).
- 조심: cards 본문을 test-plane.sh 가 아니라 lib/plane_cards.py 로 둔 건 800줄 상한 때문(섹션만 sh 에 있음). 방 카드가 등록 전인 대상 방의 new-session 줄은 오프셋을 멈춰 미룬다(그 방이 계속 등록 안 되면 뒤 줄도 막힘 — 설계 2 그대로). 카드 생성 직후엔 "진행 중"이고 다음 판에 방 상태를 따른다. 옛 sid 복귀는 호출 0 이지만 그 판 pass 가 그 카드를 방 상태로 한 번 맞출 수 있다.
- test-session-renew.sh 는 이 환경에서 HEAD 에서도 불안정(`세션을 찾지 못했어`·`FAIL: new`·wake 구간 IndexError 가 실행마다 다르게 남). 내 text·ch 단언 포함 상태로 한 번 PASS 확인, 이후 재실행은 같은 flake 로 실패.
- test-runtime-boundary.sh 는 HEAD 부터 깨져 있고 marina_plane* 은 위반 목록에 없음. 미완료 없음.

## 리뷰 반영(2차)
- Critical 1: sync_once 순서를 `_pass`(방 카드 등록만) → `_consume_events` → `_follow`(current 카드까지 상태 밀기·턴 끝 댓글·취소)로 나눴다. 새 지시 판에서 옛 카드가 진행 중으로 굳거나 턴 끝이 옛 카드에 달리지 않는다(plane_cards.py 4번에 turn-at·stopped-at 올린 판 시험).
- Important 2: 방 카드가 없어 미룬 new-session 줄은 `DEFER_MAX`(600초, 줄 ts 기준) 넘기면 로그 한 줄 남기고 버리며 오프셋을 옮긴다(시험 7b). 그래서 시험의 new-session 줄은 ts 를 T0 근처로 줘야 미룸이 유지된다.
- 댓글 순서: 📤 가 이제 같은 판의 턴 끝 댓글보다 먼저 달릴 수 있다.
