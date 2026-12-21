# T1 조각 장부·CLI
결과: 끝
커밋: (이 메모와 같은 커밋) feat(slices): 조각 장부·CLI
파일: plugin/scripts/marina_slices.py — 장부·CLI 본체(room_from_env/add/set_state/list_open/main, SLICE_STATES 확장 지점)
파일: plugin/scripts/marina.sh — `slice)` 분기 + 도움말 한 줄 · plugin/scripts/RUNTIME_MODULES — marina_slices 등록
파일: plugin/tests/lib/plane_slices.py — T1 시험 본문 · plugin/tests/test-plane.sh — `slices` 섹션 추가(T2 시험도 여기에 이어 붙인다)
진입점: marina_slices.py main() → add/set_state. 방 찾기는 sessions.json 의 stateDir == DISCORD_STATE_DIR(Discord 모듈을 못 불러서 room_sender 를 따로 읽는다)
테스트: bash plugin/tests/test-plane.sh slices → PASS test-plane slices · bash plugin/tests/test-py39-compat.sh → PASS (Python 3.9.6)
결정·조심: 이벤트 `from` 은 project/task, 파일 쓰기는 flock(slices.lock)+tmp→rename. 메모 파일은 원문 그대로 복사하고 이벤트 note 만 3,000자 자름. 모르는 키·상태는 exit 1, 방 밖은 exit 2. list 의 한글 상태는 SLICE_STATES 값(할 일·진행 중·리뷰·끝·취소)
남은 것: T2 — marina_plane_sync._consume_events 에 type=slice 줄(plane_slices.py 에 이어서 시험)
안 본 것: 실제 방에서 marina.sh 로 호출(방 밖 exit 2 만 직접 확인) · test-runtime-boundary 는 이 조각과 무관한 기존 FAIL(marina_stack_idle) 있음
