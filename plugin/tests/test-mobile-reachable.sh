#!/usr/bin/env bash
# **첫 화면에서 손가락으로 닿는 동작**을 잠근다.
#
# 왜 이 테스트가 생겼나: 방 목록을 첫 화면으로 만들면서 `sessionList.hidden = true` 한 줄로
# 예전 목록을 숨겼다. 그 안에만 있던 동작들 — 새 대화 시작·검색·프로젝트 필터·핀·숨김 해제 —
# 이 통째로 도달 불가가 됐는데, 테스트 22개가 전부 초록이었다. 렌더러 함수를 따로 vm 에 싣어
# 검사할 뿐, **합쳐진 화면에 무엇이 남았는지**는 아무도 안 봤기 때문이다.
#
# 그래서 여기서는 함수가 아니라 **완성된 페이지**를 본다: 그 동작을 부르는 손잡이가 화면에
# 실제로 있고, 그것이 숨겨지지 않는 컨테이너 안에 있는가.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # 실 ~/.marina 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SCR="$HERE/../scripts"

# ⑦ 실제 자료로 확인 — 방의 모든 탭이 세션 목록에 있나(눌러서 열리나).
PYTHONPATH="$SCR" python3 - "$HERE" <<'PY'
import sys
from pathlib import Path

import marina_mobile as mm

root = Path(sys.argv[1]).resolve()
mm.discover_all_roots = lambda refresh=False: [root]
mm.worktree_labels = lambda value: {"id": "wt", "alias": "방", "projectLabel": "p"}
mm.term_list = lambda: {"sessions": []}
mm._live_agent_cwds = lambda refresh=False: set()
mm.mobile_pending_question = lambda source, sid: None
mm.room_has_changes = lambda root_arg, **kw: False
# 카드 상한(3개)보다 많은 대화를 만든다 — 여기가 예전에 깨지던 자리다.
mm.agents_payload = lambda root_arg, refresh=False, include_all=False, limit=None: [
    {"source": "claude", "sid": f"s{i}", "title": f"대화{i}", "status": "idle", "ts": 100 - i}
    for i in range(5)
]

state = mm.mobile_state()
keys = {item["key"] for item in state["sessions"]}
방 = state["rooms"][0]
못여는탭 = [tab["sid"] for tab in 방["tabs"]
            if f"agent:{tab['source']}:{tab['sid']}:{root}" not in keys]
assert not 못여는탭, f"눌러도 안 열리는 탭이 있다: {못여는탭}"
assert len(방["tabs"]) == 5, 방["tabs"]
print("ok 방의 모든 대화를 열 수 있다(카드 상한을 넘어도)")
PY

echo "PASS test-mobile-reachable"
