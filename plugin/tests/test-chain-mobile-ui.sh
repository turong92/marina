#!/usr/bin/env bash
# 폰 화면 요소(스펙 7.2) — 고정 줄·배지·딸린 줄·메뉴. 역할 방은 "대화 N개"에 안 센다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SCR="$HERE/../scripts"
PYTHONPATH="$SCR" python3 - <<'PY'
import marina_chains as C
import marina_mobile as MM
imp = {"root": "/wt", "source": "claude", "sid": "impl", "socket": "uds:/x"}
c = C.new_chain(role="reviewer", implementer=imp, base={"p": "a"}, head={"p": "b"}, max_rounds=2, unlimited=False, now=1000.0, anchor=0)
c["roleRoom"] = {"tid": "t1", "model": "claude-sonnet-5"}; c["held"] = ["[보류] x"]
C.save_chain(c)
s = MM._session_chain_summary("claude", "impl", now=1001.0)
assert s["state"] == "reviewing" and s["round"] == 1 and s["heldCount"] == 1 and s["roleModel"] == "claude-sonnet-5", s
c["state"] = "done"; c["endedAt"] = 1002.0; c["endedReason"] = "clean"; C.save_chain(c)
assert MM._session_chain_summary("claude", "impl", now=1500.0)["state"] == "done"
assert MM._session_chain_summary("claude", "impl", now=1002.0 + 601) is None, "끝난 지 10분 넘은 묶음을 보여준다"
assert MM._session_chain_summary("claude", "nobody", now=1001.0) is None
print("PASS: 세션 묶음 요약")
PY
# 방 조립(서버) — 결과 오기 전 장부엔 역할 방 sid 가 없다. term 기록(tid)으로 찾아야 리뷰어가 딸린 줄이 된다.
PYTHONPATH="$SCR" python3 - <<'PY'
import marina_mobile as MM
import marina_chain_runtime as RT
import marina_term
chains = [{"id": "c1", "role": "reviewer", "state": "reviewing", "round": 1, "maxRounds": 2, "unlimited": False,
           "implementer": {"sid": "impl"}, "roleRoom": {"tid": "t1", "model": "m"}}]
marina_term.term_list = lambda: {"sessions": [{"tid": "t0", "agent": {"sid": "x"}}, {"tid": "t1", "agent": {"sid": "rsid"}}]}
assert RT.role_room_sid(chains[0]) == "rsid", "tid 로 역할 방 sid 를 못 찾는다"
assert RT.role_room_sid({"roleRoom": {"sid": "s9", "tid": "t1"}}) == "s9"
assert RT.role_room_sid({"roleRoom": {}}) == ""
room = {"tabs": [{"sid": "impl"}, {"sid": "rsid"}, {"sid": "other"}]}
MM._decorate_room_chain(room, chains, True, RT.role_room_sid)
assert room["tabs"][1]["roleOf"] == {"chainId": "c1", "role": "reviewer"}, room
assert room["tabs"][1]["chainEnabled"] is False, "리뷰어 방에 리뷰 보내기가 뜬다"
assert room["tabs"][0]["chainEnabled"] is True and "roleOf" not in room["tabs"][0]
assert room["chain"] == {"state": "reviewing", "round": 1, "maxRounds": 2, "unlimited": False}
off = {"tabs": [{"sid": "impl"}]}
MM._decorate_room_chain(off, [], False, RT.role_room_sid)
assert off["chain"] is None and off["tabs"][0]["chainEnabled"] is False
print("PASS: 방 조립 — 역할 방 sid 를 term 기록으로")
PY

# 훅 입양 전(또는 다른 프로세스 레지스트리) — term pid 의 Claude 세션 파일로 sid 를 찾는다.
PYTHONPATH="$SCR" python3 - <<'PY'
import json, tempfile
from pathlib import Path
import marina_chain_runtime as RT
import marina_term
d = Path(tempfile.mkdtemp())
(d / "4242.json").write_text(json.dumps({"sessionId": "from-pid"}), encoding="utf-8")
RT._claude_sessions_dir = lambda: d
marina_term.term_list = lambda: {"sessions": [{"tid": "t1", "pid": 4242, "root": "/wt", "agent": {"source": "claude", "sid": ""}}]}
chain = {"id": "c1", "state": "reviewing", "roleRoom": {"tid": "t1"}}
assert RT.role_room_sid(chain) == "from-pid", "입양 전 역할 방 sid 를 pid 세션 파일로 못 찾는다"
marina_term.term_list = lambda: {"sessions": [{"tid": "t1", "pid": 9999, "root": "/wt", "agent": {}}]}
assert RT.role_room_sid(chain) == "", "세션 파일이 없는데 sid 를 지어냈다"
print("PASS: 역할 방 sid — pid 세션 파일 폴백")
PY
