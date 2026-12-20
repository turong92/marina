#!/usr/bin/env bash
# 세션 단위 동작은 **그 세션의 root** 를 써야 한다.
#
# 형 신고: "이 세션 모바일에서 안되잖아. do not access this resource 라는데"
# 정체: 전송이 전역 selectedRoot()(워크트리 피커/프로젝트 탭이 움직이는 값)를 보냈다. 선택된 세션이
#       다른 워크트리에 있으면 서버의 agent_belongs_to_root(root, source, sid) 가 False → _forbidden()
#       → 403 "You do not have access to this resource."
#       읽기(transcript/usage)는 session.root 를 써서 200 이 나오니, "읽기는 되는데 전송만 막히는"
#       증상으로 보였다. 실제 로그도 그랬다:
#         GET  /mobile/api/transcript?root=.../worktrees/asdf   200
#         POST /mobile/api/send                                 403
#         GET  /mobile/api/services?root=.../sumin/marina       200   ← 전역 root 는 부모였다
# 드로어에서 프로젝트를 바꿔도 대화를 안 떠나게 만든 뒤 이 어긋남이 훨씬 쉬워졌다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # 실 환경 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SCR="$HERE/../scripts"

# ---------- ① 서버: 세션 root 가 아니면 실제로 막힌다(증상의 근거) ----------
PYTHONPATH="$SCR" python3 - <<'PY'
from pathlib import Path
import marina_sessions as ms

wt = Path("/tmp/wt-child")
parent = Path("/tmp/wt-parent")
ms.claude_agent_sessions = lambda refresh=False, include_all=False: {
    str(wt): [{"source": "claude", "title": "t", "ts": 0, "cliSessionId": "sid-1234"}],
    str(parent): [],
}
assert ms.agent_belongs_to_root(wt, "claude", "sid-1234") is True, "세션 root 면 통과해야 함"
assert ms.agent_belongs_to_root(parent, "claude", "sid-1234") is False, \
    "부모 root 로 보내면 막힌다 — 이게 형이 본 403 의 원인"
print("PASS ① 서버: 세션 root 만 통과 · 부모 root 는 차단(403 의 근거)")
PY

echo "PASS test-mobile-session-root"
