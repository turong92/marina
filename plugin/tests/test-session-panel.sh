#!/usr/bin/env bash
# 세션 패널 스캔성 — 스펙 docs/superpowers/specs/2026-07-31-session-panel-scannability-design.md
#   ① 정렬 결함: 예전 구조키가 .sort() 로 순서에 둔감해서, 세션에서 일해 ts 가 올라가도 화면에서
#      위로 안 올라왔다. 이제 reconciler 가 순서를 반영하되 **노드를 재사용**해야 한다(교체 아님).
#   ② 밀도: 간단(기본)에선 부제/미리보기를 CSS 로 가린다 — 토글이 재렌더를 안 부른다.
#   ③ 핀: 워크트리에 붙고 **서버 저장**(세션은 7일이면 사라져 대상이 증발한다).
#   ④ 워크트리 생성: /mobile/api/worktree-create (=/api/* 는 호스트 가드에 막힘).
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # 실 환경 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SCR="$HERE/../scripts"

# ---------- 서버: 핀 저장 ----------
PYTHONPATH="$DSCRIPTS:$SCR" python3 - <<'PY'
from pathlib import Path
import marina_mobile as mm

root = Path("/tmp/wt-pin-a")
other = Path("/tmp/wt-pin-b")
mm.safe_root = lambda value: Path(value)

assert mm.mobile_pins() == [], "처음엔 비어 있어야 함"
mm.mobile_set_pin({"root": str(root), "pinned": True})
assert mm.mobile_pins() == [str(root.resolve())], mm.mobile_pins()
mm.mobile_set_pin({"root": str(other), "pinned": True})
assert mm.mobile_pins()[0] == str(other.resolve()), "새로 꽂은 게 앞"
assert len(mm.mobile_pins()) == 2
mm.mobile_set_pin({"root": str(root), "pinned": True})       # 중복 방지
assert len(mm.mobile_pins()) == 2, mm.mobile_pins()
mm.mobile_set_pin({"root": str(root), "pinned": False})
assert mm.mobile_pins() == [str(other.resolve())], mm.mobile_pins()

# 파일이 깨져도 죽지 않는다
mm.PINS_FILE.write_text("not json", encoding="utf-8")
assert mm.mobile_pins() == []
print("PASS 서버 핀 저장: 추가/중복방지/해제/최신우선 + 깨진 파일 내성")
PY

# ---------- 서버: 라우트가 모바일 표면에 있다 ----------
# 경로가 **각각** 있는지 본다. 예전엔 세 경로가 한 줄에 붙은 모양을 통째로 grep 했는데,
# 경로가 하나 늘어 줄바꿈이 생기자 기능은 멀쩡한데 테스트만 깨졌다 — 배치가 아니라 사실을 본다.
for route in /mobile/api/pins /mobile/api/hidden /mobile/api/worktree-create; do
  grep -q "\"$route\"" "$SCR/marina_handler.py" \
    || { echo "FAIL: 모바일 라우트 미등록 ($route)"; exit 1; }
done
grep -q 'def _worktree_create' "$SCR/marina_handler.py" \
  || { echo "FAIL: 워크트리 생성이 웹/모바일 공용 함수로 분리되지 않음"; exit 1; }
grep -q 'self._worktree_create(controller, principal, body)' "$SCR/marina_handler.py" \
  || { echo "FAIL: 웹 경로가 공용 함수를 안 쓴다(중복 구현)"; exit 1; }
echo "PASS 라우트: /mobile/api/{pins,worktree-create} + 웹·모바일 공용 구현"



# ---------- ⑤ 전체보기 · 숨기기 · 작업중 오탐 ----------
PYTHONPATH="$DSCRIPTS:$SCR" python3 - <<'PY'
import time
from pathlib import Path
import marina_sessions as ms
import marina_mobile as mm

# (1) "작업 중" 은 그 세션 트랜스크립트가 최근에 쓰였을 때만. 워크트리에 무관한 프로세스가 살아 있어도
#     오래 조용하면 작업 중이 아니다(실측: 8일째 떠 있던 claude 하나가 같은 root 세션을 전부 작업중으로).
now = time.time()
root = Path("/w")
live = {root}
fresh = ms.resolve_session_liveness("claude", "s1", root, native={"status": "working", "statusTs": now - 5},
                                    event=None, live_cwds=live, live_tids={}, now=now)
stale = ms.resolve_session_liveness("claude", "s1", root, native={"status": "working", "statusTs": now - 8 * 86400},
                                    event=None, live_cwds=live, live_tids={}, now=now)
blocked = ms.resolve_session_liveness("claude", "s1", root, native={"status": "blocked", "statusTs": now - 8 * 86400},
                                      event=None, live_cwds=live, live_tids={}, now=now)
assert fresh["status"] == "working", fresh
assert stale["status"] == "idle" and stale["reason"] == "오래 조용함", stale
assert blocked["status"] == "blocked", f"답 기다리는 중엔 조용한 게 정상이라 강등하면 안 된다: {blocked}"

# (2) 전체보기는 더 넓은 창을 훑는다(기본 7일 / 전체 90일) — 캐시 칸도 따로 써야 기본 폴링이 안 느려진다.
assert ms.AGENTS_MAX_AGE < ms.AGENTS_MAX_AGE_ALL, "전체보기 창이 기본보다 넓어야 한다"
import inspect
src = inspect.getsource(ms.claude_agent_sessions)
assert "include_all" in src and "_claude_agents_all_cache" in src, "전체보기 캐시가 분리되지 않았다"
# 소속 확인은 넓은 색인으로 — 오래된 세션에 전송이 막히면 전체보기가 반쪽이 된다
belongs = inspect.getsource(ms.agent_belongs_to_root)
assert "claude_agent_sessions(refresh, True)" in belongs, "소속 확인이 좁은 색인을 쓴다"

# (3) 숨기기: 서버 저장 · 토글 · 기본 목록에서 제외 · 전체보기에선 포함
assert mm.mobile_hidden() == []
mm.mobile_set_hidden({"source": "claude", "sid": "abc", "hidden": True})
assert mm.mobile_hidden() == ["claude:abc"], mm.mobile_hidden()
mm.mobile_set_hidden({"source": "claude", "sid": "abc", "hidden": True})    # 중복 방지
assert mm.mobile_hidden() == ["claude:abc"]
mm.mobile_set_hidden({"source": "claude", "sid": "abc", "hidden": False})
assert mm.mobile_hidden() == []
for bad in ({"source": "nope", "sid": "x"}, {"source": "claude", "sid": ""}):
    try:
        mm.mobile_set_hidden({**bad, "hidden": True})
    except ValueError:
        pass
    else:
        raise AssertionError(bad)
mm.HIDDEN_FILE.write_text("not json", encoding="utf-8")
assert mm.mobile_hidden() == [], "깨진 파일에도 죽지 않아야"
mm.HIDDEN_FILE.unlink(missing_ok=True)
print("PASS ⑤ 작업중 오탐 강등 + 전체보기 창/캐시 분리 + 숨기기 저장")
PY
echo "PASS test-session-panel"
