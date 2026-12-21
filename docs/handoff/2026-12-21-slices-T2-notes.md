# T2 Plane 비추기
결과: 끝
커밋: (이 메모와 같은 커밋) feat(slices): Plane 조각 카드 비추기
파일: plugin/scripts/marina_plane_sync.py — `_slice_line`(slice 줄 → 카드 만들기/PATCH/📝 댓글), `_consume_events` 에 slice 분기·SLICE_LINE_CALLS=3, STATE_NAMES 에 done "끝", `_ensure_project` 가 상태 수 모자란 옛 캐시를 다시 읽어 채움
파일: plugin/tests/lib/plane_slices.py — T2 시험을 T1 시험 뒤에 이어 붙임(가짜 Plane, plane_env 사용)
진입점: marina_plane_sync._consume_events → _slice_line. link["slices"][키] = {issueId, projectId, pushed, noted}
테스트: bash plugin/tests/test-plane.sh (전 섹션 PASS) · bash plugin/tests/test-py39-compat.sh → PASS
결정·조심: noted 는 note 의 md5 — PlaneDown 으로 줄을 다시 읽거나 같은 note 가 상태만 바뀐 줄에 또 와도 댓글이 겹치지 않게 했다(스펙 link 모양에 한 키 추가). 매 호출 뒤 ent 를 바로 갱신한다. sid 의 지시 카드가 없으면 parent=방 카드. 모르는 상태·PlaneError(4xx)는 skipped 로 건너뛰고 오프셋은 옮긴다
안 본 것: 실제 Plane(v1.5.2) 화면에서 parent 두 겹 표시 · 방 카드 취소 시 조각 카드 정리(범위 밖, 안 함)
