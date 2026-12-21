#!/usr/bin/env bash
# Plane 연동 시험 한 파일 — 섹션: client · state(상태 판정) · sync(등록·밀기·턴 끝 댓글) · comments(room-send) · cards(지시 카드) · slices(조각 장부·CLI) · tick(주기·CLI).
# 사용: bash plugin/tests/test-plane.sh [client|state|sync|comments|cards|slices|tick ...]   (인자 없으면 전부)
# 시험 파일 수 상한(scripts/test-budget/budget.json) 때문에 Plane 시험은 이 파일 하나에 둔다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # 실 ~/.marina 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SCRIPTS="$HERE/../scripts"
SCR="$SCRIPTS"

section_client() {
PYTHONPATH="$SCRIPTS:$HERE/lib" python3 - <<'PY'
import json, os, socket, stat, sys, tempfile, urllib.request
from pathlib import Path
import marina_plane as mp
from fake_plane import FakePlane

fails = []
def check(cond, msg):
    if not cond:
        fails.append(msg)

home = Path(os.environ["MARINA_HOME"])
fp = FakePlane.start(Path(tempfile.mkdtemp(prefix="fake-plane-", dir=str(home))), projects=["MAR", "OVA"])
try:
    key = fp.key
    c = mp.Client(fp.base, "sumin", key)
    projs = c.projects()
    check({p["identifier"] for p in projs} == {"MAR", "OVA"}, f"projects: {projs}")
    pid = next(p["id"] for p in projs if p["identifier"] == "MAR")

    # X-API-Key 헤더 + 경로
    log = fp.log()
    check(log and log[0]["headers"].get("x-api-key") == key, f"X-API-Key 헤더: {log[:1]}")
    st = c.states(pid)
    todo = next(s for s in st if s["group"] == "unstarted")
    fp.clear_log()
    a = c.create_issue(pid, "일감 A", "<p>본문</p>", todo["id"], "proj/a@1")
    r = fp.log()[0]
    check(r["method"] == "POST" and r["path"] == f"/api/v1/workspaces/sumin/projects/{pid}/work-items/", f"일감 경로: {r}")
    check(r["body"]["external_source"] == "marina" and r["body"]["external_id"] == "proj/a@1"
          and r["body"]["state"] == todo["id"] and r["body"]["description_html"] == "<p>본문</p>", f"일감 본문: {r['body']}")
    check(a.get("id") and not a.get("duplicate"), f"create_issue 결과: {a}")

    # 409 → 기존 id
    fp.clear_log()
    a2 = c.create_issue(pid, "일감 A 다시", "<p>x</p>", todo["id"], "proj/a@1")
    check(a2["id"] == a["id"] and a2.get("duplicate") is True, f"409 는 기존 id: {a2} vs {a}")
    check(len(fp.issues()) == 1, "409 로 일감이 늘지 않음")

    # 수정·댓글·연결·상태
    b = c.create_issue(pid, "일감 B", "<p>b</p>", todo["id"], "proj/b@1")
    started = next(s for s in st if s["group"] == "started")
    fp.clear_log()
    c.update_issue(pid, a["id"], state=started["id"])
    r = fp.log()[0]
    check(r["method"] == "PATCH" and r["path"] == f"/api/v1/workspaces/sumin/projects/{pid}/work-items/{a['id']}/"
          and r["body"] == {"state": started["id"]}, f"update_issue: {r}")
    check(fp.issues()[a["id"]]["state"] == started["id"], "가짜 서버에서 상태가 바뀜")
    fp.clear_log()
    c.add_comment(pid, a["id"], "<p>hi</p>")
    r = fp.log()[0]
    check(r["method"] == "POST" and r["path"].endswith(f"/work-items/{a['id']}/comments/") and r["body"] == {"comment_html": "<p>hi</p>"}, f"comment: {r}")
    check(not hasattr(c, "add_relation"), "연결(relates_to)은 레퍼런스 최소판에서 뺌")
    ns = c.create_state(pid, "형 필요", "started")
    check(ns["name"] == "형 필요" and ns["group"] == "started", f"create_state: {ns}")
    c.update_state(pid, ns["id"], "리뷰")
    check(any(s["name"] == "리뷰" for s in c.states(pid)), "update_state 반영")

    # 커서 페이지 — 3건을 2개씩
    c.create_issue(pid, "일감 C", "<p>c</p>", todo["id"], "proj/c@1")
    fp.config(page_size=2)
    fp.clear_log()
    got = c.list_issues(pid)
    gets = [x for x in fp.log() if x["method"] == "GET"]
    check(len(got) == 3 and len({i["id"] for i in got}) == 3, f"커서 두 페이지를 다 읽음: {len(got)}")
    check(len(gets) == 2, f"GET 두 번: {len(gets)}")
    fp.config(page_size=100)

    # 잘못된 키 → 401 → PlaneError(Down 아님)
    try:
        mp.Client(fp.base, "sumin", "wrong-key-value").projects()
        check(False, "틀린 키는 실패해야 함")
    except mp.PlaneDown:
        check(False, "401 은 PlaneDown 이 아님")
    except mp.PlaneError as e:
        check("wrong-key-value" not in str(e), "오류에 키가 없음(401)")

    # 장애 주입
    for mode in ("503", "429", "reject"):
        fp.mode(mode)
        try:
            c.projects(); check(False, f"{mode} 는 PlaneDown 이어야 함")
        except mp.PlaneDown:
            pass
        except Exception as e:
            check(False, f"{mode}: PlaneDown 아닌 {type(e).__name__}")
    fp.mode("delay:1.5")
    try:
        mp.Client(fp.base, "sumin", key, timeout=0.4).projects(); check(False, "지연은 PlaneDown")
    except mp.PlaneDown:
        pass
    fp.mode("off")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); dead = s.getsockname()[1]; s.close()
    try:
        mp.Client(f"http://127.0.0.1:{dead}", "sumin", key).projects(); check(False, "연결 거부는 PlaneDown")
    except mp.PlaneDown:
        pass
    check(mp.Client(fp.base, "sumin", key).timeout == 5.0, "기본 타임아웃 5초")

    # 400 → PlaneError, 메시지에 키 없음 (가짜는 400 본문에 받은 키를 되돌려 준다)
    fp.mode("400")
    req = urllib.request.Request(fp.base + "/api/v1/workspaces/sumin/projects/", headers={"X-API-Key": key})
    try:
        urllib.request.urlopen(req)
    except urllib.error.HTTPError as e:
        check(key in e.read().decode(), "전제: 가짜 400 본문이 키를 되돌려 줌")
    try:
        c.projects(); check(False, "400 은 PlaneError")
    except mp.PlaneDown:
        check(False, "400 은 PlaneDown 이 아님")
    except mp.PlaneError as e:
        check(key not in str(e) and e.status == 400, f"400 메시지에 키가 없음: {e}")
    fp.mode("off")

    # budget — 요청마다 줄고, 바닥나면 네트워크 없이 멈춤
    c2 = mp.Client(fp.base, "sumin", key); c2.budget = 2
    fp.clear_log()
    c2.projects(); c2.projects()
    try:
        c2.projects(); check(False, "budget 0 이면 BudgetExhausted")
    except mp.BudgetExhausted:
        pass
    check(len(fp.log()) == 2 and c2.budget == 0, f"budget 소진 뒤 요청 없음: {len(fp.log())}")
finally:
    fp.stop()

# 키 파일
kh = Path(tempfile.mkdtemp(prefix="plane-key-", dir=str(home)))
check(mp.read_key(kh) == "", "키 없으면 빈 문자열")
mp.save_key(kh, "secret-abc\n")
kf = kh / "plane" / "api-key"
check(kf.is_file() and stat.S_IMODE(kf.stat().st_mode) == 0o600, f"키 파일 권한: {oct(stat.S_IMODE(kf.stat().st_mode)) if kf.exists() else '없음'}")
check(mp.read_key(kh) == "secret-abc", "키 읽기(개행 제거)")
os.chmod(kf, 0o644); mp.save_key(kh, "secret-def")
check(stat.S_IMODE(kf.stat().st_mode) == 0o600 and mp.read_key(kh) == "secret-def", "덮어써도 600")

# 설정
ch = Path(tempfile.mkdtemp(prefix="plane-cfg-", dir=str(home)))
check(mp.load_config(ch) is None, "설정 없음 → None")
(ch / "plane.json").write_text(json.dumps({"enabled": False, "baseUrl": "http://x"}))
check(mp.load_config(ch) is None, "enabled 거짓 → None")
(ch / "plane.json").write_text("{깨짐")
check(mp.load_config(ch) is None, "깨진 JSON → None")
(ch / "plane.json").write_text(json.dumps({"enabled": True, "baseUrl": "http://x", "workspace": "sumin"}))
cfg = mp.load_config(ch)
check(cfg and cfg["workspace"] == "sumin", f"enabled 참 → dict: {cfg}")

if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
print("PASS test-plane-client")
PY
}

section_state() {
  local TMP; TMP="$(mktemp -d)"
PYTHONPATH="$SCR" python3 - "$TMP" <<'PY'
import json
import sys
from pathlib import Path

import marina_plane_sync as ps

tmp = Path(sys.argv[1])
fails = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        fails.append(msg)


def sd(name, **files):
    d = tmp / "sd" / name
    d.mkdir(parents=True)
    for k, v in files.items():
        (d / k.replace("_", "-", 1) if k in ("turn_at", "stopped_at") else d / k).write_text(v)
    return d


NOW = 300
alive = {"v": True}
ps._tmux_alive = lambda rec: alive["v"]       # tmux 는 가짜 — 방이 켜져 있는지만 바꾼다


def rec_of(d, **kw):
    r = {"project": "marina", "task": "t", "stateDir": str(d), "createdAt": 1000}
    r.update(kw)
    return r


# --- room_state — 할 일·진행 중·리뷰 셋만(형 필요·끝은 레퍼런스 최소판에서 뺌) ---
check(ps.room_state(rec_of(sd("none")), NOW) == "todo", "둘 다 없음 -> todo")
check(ps.room_state(rec_of(sd("work", turn_at="200\n")), NOW) == "working", "turn-at 만 -> working")
check(ps.room_state(rec_of(sd("work2", turn_at="200\n", stopped_at="100\n")), NOW) == "working", "turn-at > stopped-at -> working")
check(ps.room_state(rec_of(sd("rev", turn_at="100\n", stopped_at="200\n")), NOW) == "review", "stopped-at >= turn-at -> review")
check(ps.room_state(rec_of(sd("rev2", turn_at="100\n", stopped_at="100\n")), NOW) == "review", "stopped-at == turn-at -> review")
check(ps.room_state(rec_of(sd("rev3", stopped_at="100\n")), NOW) == "review", "stopped-at 만 -> review")
check(ps.room_state(rec_of(sd("junk", turn_at="abc", stopped_at="")), NOW) == "todo", "깨진 숫자는 0 으로 -> todo")
check(ps.room_state({"project": "marina", "task": "x"}, NOW) == "todo", "stateDir 없음 -> todo")
q = sd("q", turn_at="200\n", **{"question.json": "{}", "perm-x.json": "{}"})
check(ps.room_state(rec_of(q), NOW) == "working", "question.json·perm 이 있어도 진행 중(입력 대기는 이슈 상태가 아니다)")
# tmux 가 죽은 방은 working 을 안 냄, 오래된 turn-at 은 working 아님(10분 상한)
alive["v"] = False
check(ps.room_state(rec_of(sd("deadwork", turn_at="200\n")), NOW) == "review", "꺼진 방의 turn-at -> working 아님")
alive["v"] = True
check(ps.room_state(rec_of(sd("stale", turn_at="200\n")), 200 + 601) == "review", "turn-at 10분 넘음 -> working 아님(Stop 훅 누락)")
check(ps.room_state(rec_of(sd("fresh", turn_at="200\n")), 200 + 599) == "working", "turn-at 10분 안 -> working")
check(not any(hasattr(ps, n) for n in ("is_merged", "_needs_owner", "_retire", "_poll_owner_close", "_own_commits")), "합침·형 필요·retire·닫음 폴링 코드가 없다")

# --- eligible ---
cfg = {"projects": {"marina": "MAR"}}
check(ps.eligible({"project": "marina", "task": "t"}, cfg) is True, "kind 없는 방 -> 참")
check(ps.eligible({"project": "marina", "task": "t", "kind": "codex"}, cfg) is True, "codex -> 참")
check(ps.eligible({"project": "marina", "task": "t", "kind": "gemini"}, cfg) is True, "gemini -> 참")
for k in ("chat", "chat-lobby", "dev-lobby"):
    check(ps.eligible({"project": "marina", "task": "t", "kind": k}, cfg) is False, f"{k} -> 거짓")
check(ps.eligible({"project": "other", "task": "t"}, cfg) is False, "매핑 밖 프로젝트 -> 거짓")
check(ps.eligible({"project": "marina", "task": "t", "archived": {"head": "x"}}, cfg) is False, "보관 방 -> 거짓")

# --- issue_title / external_id ---
wt = tmp / "proj" / ".claude" / "worktrees" / "feat-x"
(wt / ".workspace" / "marina" / "feat-x").mkdir(parents=True)
r = {"project": "marina", "task": "task-name", "title": "제목", "root": str(wt), "createdAt": 5}
check(ps.issue_title(r) == "제목", "별칭 없으면 title")
(wt / ".workspace" / "marina" / "feat-x" / "meta.json").write_text(json.dumps({"alias": "별칭"}))
check(ps.issue_title(r) == "별칭", "별칭 > title")
check(ps.issue_title({"project": "marina", "task": "task-name"}) == "task-name", "title 도 없으면 task")
check(ps.issue_title({"project": "marina", "task": "t", "title": "가" * 300}) == "가" * 255, "256자 이상 -> 255자로 자름")
check(ps.issue_title({"project": "marina", "task": "t", "title": "나" * 255}) == "나" * 255, "255자는 그대로")
check(ps.external_id({"project": "marina", "task": "t", "createdAt": 1234}) == "marina/t@1234", "external_id 에 createdAt")
check(ps.external_id({"project": "marina", "task": "t", "createdAt": 1}) != ps.external_id({"project": "marina", "task": "t", "createdAt": 2}), "같은 작업 이름도 다시 만들면 다른 id")

print("")
print("FAILED: %d" % len(fails) if fails else "ALL PASS")
sys.exit(1 if fails else 0)
PY
  rm -rf "${TMP:?}"
}

section_sync() {
PYTHONPATH="$SCRIPTS:$HERE/lib" python3 - <<'PY'
# sync_once·state.json·setup. 시나리오마다 가짜 Plane 과 격리 홈을 새로 띄운다.
from plane_env import *   # Env·check·fails·헬퍼 — lib/plane_env.py
# 1) setup — 이름만 바꾸고 리뷰 하나만 더함, Backlog 는 그대로, 두 번째는 변화 0
e = Env(run_setup=False)
try:
    pid = pid_of(e, "MAR")
    e.client.create_state(pid, "Backlog", "backlog")
    r1 = ps.setup(e.home, e.client)
    names = sorted(s["name"] for s in e.fp.states(pid))
    check(names == sorted(["Backlog", "할 일", "진행 중", "끝", "취소", "리뷰"]), f"setup 뒤 상태 이름: {names}")
    groups = {s["name"]: s["group"] for s in e.fp.states(pid)}
    check("형 필요" not in groups and groups["리뷰"] == "started" and groups["Backlog"] == "backlog", f"그룹: {groups}")
    n = len(e.fp.states(pid))
    e.fp.clear_log()
    r2 = ps.setup(e.home, e.client)
    check(len(e.fp.states(pid)) == n and not e.writes(), f"setup 두 번째는 쓰기 0: {e.writes()}")
    check(r1.get("renamed") == 8 and r1.get("created") == 2 and not r2.get("renamed") and not r2.get("created"), f"setup 결과: {r1} {r2}")
finally:
    e.stop()

# 2) 등록 — 방 둘 → 일감 둘, 한 판 더 → 변화 0. 대상 아닌 방은 건너뜀
e = Env()
try:
    e.room("a"); e.room("b", project="ovation")
    e.recs.append({"project": "chat", "task": "x", "kind": "chat", "stateDir": str(e.d / "sd" / "none"), "createdAt": 5})
    e.recs.append({"project": "other", "task": "y", "stateDir": str(e.d / "sd" / "none"), "createdAt": 5}); e.save()
    r = e.sync(T0)
    check(r["created"] == 2 and not r["down"] and r["comments"] == 0 and "relations" not in r and "retired" not in r, f"첫 판: {r}")
    check(len(e.fp.issues()) == 2, f"일감 둘: {len(e.fp.issues())}")
    st = e.state()
    link = st["links"]["marina/a@%d" % (T0 - 100)]
    check(link["ref"] == "marina/a" and link["pushed"] == "todo" and link.get("seq") and set(link) == {"ref", "projectId", "issueId", "seq", "pushed", "lastStop"}, f"link 모양: {link}")
    check(issue_state_name(e, link["issueId"]) == "할 일", "처음 상태 할 일")
    e.fp.clear_log()
    r = e.sync(T0 + 60)
    check(r["created"] == 0 and r["updated"] == 0 and not e.writes(), f"둘째 판 변화 0: {r} {e.writes()}")

    # 3) turn-at → 진행 중 PATCH 한 번
    sd = Path(e.recs[0]["stateDir"]); (sd / "turn-at").write_text(str(T0 + 100))
    e.fp.clear_log()
    r = e.sync(T0 + 120)
    patches = [x for x in e.writes() if x["method"] == "PATCH"]
    check(r["updated"] == 1 and len(patches) == 1, f"진행 중 PATCH 한 번: {r} {len(patches)}")
    check(issue_state_name(e, link["issueId"]) == "진행 중", "상태 진행 중")
    e.fp.clear_log(); e.sync(T0 + 180)
    check(not e.writes(), "같은 상태면 PATCH 0")

    # 4) question.json 은 이슈 상태를 안 바꾼다(진행 중 그대로). 턴 끝 → 리뷰 PATCH 와 같은 판에 짧은 댓글 하나
    (sd / "question.json").write_text("{}")
    e.fp.clear_log(); e.sync(T0 + 240)
    check(issue_state_name(e, link["issueId"]) == "진행 중" and not e.writes(), "question.json 은 상태를 안 바꿈")
    (sd / "question.json").unlink(); (sd / "stopped-at").write_text(str(T0 + 300))
    e.fp.clear_log(); r = e.sync(T0 + 300)
    check(issue_state_name(e, link["issueId"]) == "리뷰", "턴 끝 → 리뷰")
    cm = e.comments_of("marina/a@%d" % (T0 - 100))
    check(r["updated"] == 1 and r["comments"] == 1 and cm == ["<p>✅ 턴 끝</p>"], f"턴 끝 댓글 하나: {r} {cm}")
    e.fp.clear_log(); e.sync(T0 + 330)
    check(not e.writes() and len(e.fp.comments()) == 1, "같은 판정이면 댓글도 다시 안 씀")
    (sd / "turn-at").write_text(str(T0 + 340)); e.sync(T0 + 360)
    check(issue_state_name(e, link["issueId"]) == "진행 중" and len(e.fp.comments()) == 1, "리뷰 → 진행 중 은 댓글 없음")
    (sd / "stopped-at").write_text(str(T0 + 380)); e.sync(T0 + 400)
    check(len(e.comments_of("marina/a@%d" % (T0 - 100))) == 2, "다음 턴 끝에 한 번 더")

    # 5) 방이 사라지면 취소, 다시 안 밀음. 보관 방은 취소가 아님
    gone = e.recs.pop(1); e.save()
    e.fp.clear_log()
    r = e.sync(T0 + 420)
    lb = e.state()["links"]["ovation/b@%d" % (T0 - 100)]
    check(r["updated"] == 1 and issue_state_name(e, lb["issueId"]) == "취소", f"방이 사라짐 → 취소: {r}")
    e.fp.clear_log(); e.sync(T0 + 450)
    check(not [x for x in e.writes() if x["method"] == "PATCH"], "취소는 다시 안 밀음")
    e.recs[0]["archived"] = {"at": 1, "branch": "x", "head": "deadbeef"}; e.save()
    e.fp.clear_log(); e.sync(T0 + 480)
    check(not [x for x in e.writes() if x["method"] == "PATCH"], "보관된 방은 취소로 밀지 않음")
finally:
    e.stop()

# 6) state.json 을 지우고 돌려도 일감이 늘지 않음(409), 상태가 같으면 PATCH 도 없음
e = Env()
try:
    e.room("a"); e.room("b")
    e.sync(T0)
    (e.home / "plane" / "state.json").unlink()
    e.fp.clear_log()
    r = e.sync(T0 + 60)
    check(len(e.fp.issues()) == 2 and r["created"] == 0, f"state.json 없어도 일감 둘: {r}")
    check(len(e.state()["links"]) == 2 and not [x for x in e.writes() if x["method"] == "PATCH"], "link 복구, PATCH 0")
    # 깨진 state.json 은 사본을 남기고 새로 시작
    (e.home / "plane" / "state.json").write_text("{깨짐")
    r = e.sync(T0 + 120)
    broken = list((e.home / "plane").glob("state.json.broken-*"))
    check(len(broken) == 1 and broken[0].read_text() == "{깨짐" and len(e.fp.issues()) == 2 and len(e.state()["links"]) == 2,
          f"깨진 state 사본 {broken} 일감 {len(e.fp.issues())}")
finally:
    e.stop()

# 7) 형이 Plane 에서 손으로 옮긴 건 폴링하지 않는다 — 계산 상태가 안 변하면 그대로, 다음 변화 때 덮는다
e = Env()
try:
    rec = e.room("a"); sd = Path(rec["stateDir"])
    e.sync(T0)
    key = "marina/a@%d" % (T0 - 100)
    iid = e.state()["links"][key]["issueId"]
    pid = e.state()["projects"]["MAR"]["id"]
    done_id = next(s["id"] for s in e.fp.states(pid) if s["name"] == "끝")
    e.client.update_issue(pid, iid, state=done_id)           # 형이 Plane 에서 끝으로 옮김
    e.fp.clear_log()
    for k in range(1, 12):
        r = e.sync(T0 + 60 * k)
    check(issue_state_name(e, iid) == "끝" and e.fp.log() == [], f"손으로 옮겨도 안 건드림·읽지도 않음: {[x['method'] + x['path'] for x in e.fp.log()]}")
    (sd / "turn-at").write_text(str(T0 + 800)); e.sync(T0 + 900)
    check(issue_state_name(e, iid) == "진행 중", "다음 변화 때 덮어씀")
finally:
    e.stop()

# 8) 한 판 호출 한도 — 남은 방은 다음 판
e = Env()
try:
    for i in range(12):
        e.room("r%02d" % i)
    ps.MAX_CALLS = 6
    r = e.sync(T0)
    n1 = len(e.fp.issues())
    check(0 < n1 < 12 and r["created"] == n1 and not r["down"], f"한도 안에서만 등록: {n1} {r}")
    check(e.client.budget is not None and e.client.budget >= 0, "budget 은 음수가 안 됨")
    for k in range(10):
        e.sync(T0 + 60 * (k + 1))
    check(len(e.fp.issues()) == 12 and len(e.state()["links"]) == 12, f"여러 판 뒤 전부: {len(e.fp.issues())}")
    ps.MAX_CALLS = 40
finally:
    e.stop()

# 9) 도중에 PlaneDown — 성공한 것만 state 에 남고 예외는 안 나감, 다음 판에 이어서
e = Env()
try:
    for i in range(4):
        e.room("d%d" % i)
    e.fp.mode("503", after=1)                       # 첫 생성만 성공(상태 id 는 setup 이 캐시해 둠)
    r = e.sync(T0)
    check(r["down"] is True and r["created"] == 1, f"PlaneDown: {r}")
    check(len(e.state()["links"]) == 1 and len(e.fp.issues()) == 1, "성공한 것만 state 에")
    e.fp.mode("off")
    r = e.sync(T0 + 60)
    check(not r["down"] and r["created"] == 3 and len(e.fp.issues()) == 4, f"다음 판에 이어서: {r}")
finally:
    e.stop()

# 10) 설정이 없거나 꺼져 있으면 아무것도 안 함, sessions.json 이 깨졌으면 취소하지 않음
e = Env()
try:
    e.room("a"); e.sync(T0)
    (e.home / "sessions.json").write_text("{깨짐")
    e.fp.clear_log()
    r = e.sync(T0 + 60)
    check(not e.writes() and r["updated"] == 0, f"sessions.json 이 깨졌으면 취소 안 함: {r}")
    (e.home / "plane.json").write_text(json.dumps({"enabled": False}))
    e.fp.clear_log(); r = e.sync(T0 + 120)
    check(not e.fp.log() and r["created"] == 0, "enabled 거짓이면 네트워크 0")
finally:
    e.stop()

# 13) 턴 끝 댓글은 stopped-at 기준 — 짧은 턴(working 을 못 봄)도 한 번, 오래된 turn-at(안 끝남)은 0, 옛 link(lastStop 없음)는 0
e = Env()
try:
    a = e.room("a"); b = e.room("b"); c = e.room("c")
    e.sync(T0)
    for r_, k in ((a, "a"),):
        (Path(r_["stateDir"]) / "turn-at").write_text(str(T0 + 10)); (Path(r_["stateDir"]) / "stopped-at").write_text(str(T0 + 15))
    (Path(b["stateDir"]) / "turn-at").write_text(str(T0 + 10))             # 안 끝난 턴 — 10분 넘어 review 로 보임
    e.sync(T0 + 700)
    ca = e.comments_of("marina/a@%d" % (T0 - 100)); cb = e.comments_of("marina/b@%d" % (T0 - 100))
    check(ca == ["<p>✅ 턴 끝</p>"], f"짧은 턴(working 안 거침) → 댓글 1: {ca}")
    check(issue_state_name(e, e.state()["links"]["marina/b@%d" % (T0 - 100)]["issueId"]) == "리뷰" and cb == [], f"10분 넘은 turn-at → 상태는 리뷰여도 댓글 0: {cb}")
    e.sync(T0 + 760)
    check(len(e.fp.comments()) == 1, "같은 stopped-at 은 다시 안 씀")
    st = e.state(); lk = st["links"]["marina/c@%d" % (T0 - 100)]; lk.pop("lastStop", None)
    (Path(c["stateDir"]) / "stopped-at").write_text(str(T0 + 20))
    (e.home / "plane" / "state.json").write_text(json.dumps(st))
    e.sync(T0 + 820)
    check(len(e.fp.comments()) == 1 and e.state()["links"]["marina/c@%d" % (T0 - 100)]["lastStop"] == T0 + 20, "옛 link(lastStop 없음) → 현재 값으로 채우고 댓글 0")
finally:
    e.stop()

print("")
print("FAILED: %d" % len(fails) if fails else "PASS test-plane sync")
sys.exit(1 if fails else 0)
PY
}

section_comments() {
PYTHONPATH="$SCRIPTS:$HERE/lib" python3 - <<'PY'
# room-events.jsonl 소비 — room-send 는 보낸 방 일감에만 📤 댓글, 오프셋
from plane_env import *

def ext(task, project="marina"):
    return "%s/%s@%d" % (project, task, T0 - 100)

def setup_env():
    e = Env()
    e.room("a"); e.room("b"); e.room("c", project="ovation")
    e.sync(T0); e.sync(T0 + 60)
    return e

# 1) A→B — 보낸 방 A 에만 📤, 받는 방 B 에는 없음. 한 번 더 돌려도 늘지 않음
e = setup_env()
try:
    e.event("marina/a", "marina/b", "빌드 확인해줘")
    r = e.sync(T0 + 120)
    ca = e.comments_of(ext("a"))
    check(r["comments"] == 1 and ca == ["<p>📤 → marina/b: 빌드 확인해줘</p>"] and e.comments_of(ext("b")) == [], f"보낸 방에만 📤: {r} {ca}")
    check(e.state()["eventsOffset"] == (e.home / "room-events.jsonl").stat().st_size, "오프셋이 끝으로 감")
    e.sync(T0 + 180)
    check(len(e.fp.comments()) == 1, "다시 돌려도 댓글 그대로")

    # 2) 터미널이 보냄 → 댓글 없음. 이스케이프·길이 자름
    e.event("터미널", "marina/b", "터미널에서")
    e.event("marina/a", "marina/b", '<script>&"x' + "가" * 500)
    e.sync(T0 + 240)
    ca = e.comments_of(ext("a"))
    check(len(ca) == 2 and "&lt;script&gt;&amp;&quot;x" in ca[1] and "<script>" not in ca[1] and ca[1].endswith("…</p>") and len(ca[1]) < 400, f"이스케이프·자름: {ca[1][:80]} {len(ca[1])}")
    check(e.comments_of(ext("b")) == [], "터미널이 보낸 건 아무 방에도 댓글 없음, 받는 방도 없음")

    # 3) 일감 없는 방이 보냄·깨진 줄·다른 type 은 건너뛰고 오프셋은 옮김
    e.event("marina/nolink", "marina/b", "없는 방")
    e.event("x", "y", "z", raw="{깨짐")
    e.event("x", "y", "z", raw=json.dumps({"type": "other", "from": "marina/a", "to": "marina/b"}))
    r = e.sync(T0 + 300)
    check(r["comments"] == 0 and len(e.fp.comments()) == 2, f"건너뜀: {r}")
    check(e.state()["eventsOffset"] == (e.home / "room-events.jsonl").stat().st_size, "깨진 줄까지 넘어 오프셋이 끝")

    # 4) 오프셋이 파일보다 크면 0부터 다시
    st = e.state(); st["eventsOffset"] = 10 ** 6
    (e.home / "plane" / "state.json").write_text(json.dumps(st))
    before = len(e.fp.comments())
    e.sync(T0 + 360)
    check(len(e.fp.comments()) > before and e.state()["eventsOffset"] == (e.home / "room-events.jsonl").stat().st_size,
          f"오프셋 초과 → 처음부터 다시 읽음: {len(e.fp.comments())} > {before}")
finally:
    e.stop()

# 5) 댓글에서 PlaneDown — 오프셋 그대로, 다음 판에 그 줄부터
e = setup_env()
try:
    e.event("marina/a", "marina/b", "첫째")
    e.fp.mode("503")
    r = e.sync(T0 + 120)
    check(r["down"] is True and e.state()["eventsOffset"] == 0, f"PlaneDown: 오프셋 그대로 {r} {e.state()['eventsOffset']}")
    e.fp.mode("off")
    e.sync(T0 + 180)
    check(len(e.comments_of(ext("a"))) == 1 and e.state()["eventsOffset"] > 0, "다음 판에 그 줄부터 — 📤 도착")
finally:
    e.stop()

# 6) I4 — 호출 한도가 없으면 줄을 시작하지 않는다(오프셋 그대로), 다음 판에 한 번만 올라간다
e = setup_env()
try:
    e.event("marina/a", "marina/b", "한도 직전")
    full = ps.MAX_CALLS
    ps.MAX_CALLS = 0
    try:
        e.sync(T0 + 120)
    finally:
        ps.MAX_CALLS = full
    check(e.state()["eventsOffset"] == 0 and e.fp.comments() == [], "I4 예산 0 이면 줄을 안 시작")
    e.sync(T0 + 180); e.sync(T0 + 240)
    check(len(e.comments_of(ext("a"))) == 1, "I4 다음 판에 한 번만")
finally:
    e.stop()

# 7) I7 — state.json 을 새로 만들면 지난 줄을 다시 올리지 않고 현재 파일 끝에서 시작
e = Env(run_setup=False)
try:
    e.room("a"); e.room("b")
    e.event("marina/a", "marina/b", "켜기 전 줄")
    ps.setup(e.home, e.client)
    e.sync(T0)
    check(len(e.fp.comments()) == 0 and e.state()["eventsOffset"] == (e.home / "room-events.jsonl").stat().st_size,
          f"I7 처음 켤 때 지난 줄은 안 올림: {len(e.fp.comments())}")
    e.event("marina/a", "marina/b", "켠 뒤 줄")
    e.sync(T0 + 60)
    check(len(e.fp.comments()) == 1, f"I7 켠 뒤 줄은 올림: {len(e.fp.comments())}")
    (e.home / "plane" / "state.json").unlink()
    e.sync(T0 + 120); e.sync(T0 + 180)
    check(len(e.fp.comments()) == 1, f"I7 state.json 을 잃어도 지난 줄 재게시 0: {len(e.fp.comments())}")
finally:
    e.stop()

print("")
print("FAILED: %d" % len(fails) if fails else "PASS test-plane comments")
sys.exit(1 if fails else 0)
PY
}

section_cards() {
PYTHONPATH="$SCRIPTS:$HERE/lib" python3 "$HERE/lib/plane_cards.py"
}

section_tick() {
SCRIPTS_DIR="$SCRIPTS" PYTHONPATH="$SCRIPTS:$HERE/lib" python3 - <<'PY'
# T7 — tick(주기 실행)·status·key-save·sync --dry-run
import contextlib, io, stat, subprocess
from plane_env import *

SCRIPTS = os.environ["SCRIPTS_DIR"]

def run_tick(e, now):
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        r = ps.tick(e.home, now)
    return r, [l for l in buf.getvalue().splitlines() if l.strip()]

def cli(e, *args, key=None):
    env = dict(os.environ, MARINA_HOME=str(e.home))
    env.pop("PLANE_API_KEY", None)
    if key:
        env["PLANE_API_KEY"] = key
    return subprocess.run(["bash", SCRIPTS + "/marina.sh", "plane", *args], env=env, capture_output=True, text=True, timeout=60)

# 1) 설정이 없으면 off — 네트워크 0, 로그 0
e = Env(run_setup=False)
try:
    (e.home / "plane.json").unlink()
    e.fp.clear_log()
    r, logs = run_tick(e, T0)
    check(r == "off" and logs == [] and e.fp.log() == [], f"설정 없음: {r} {logs} {e.fp.log()}")
finally:
    e.stop()

# 2) 키가 없으면 off 와 로그 한 줄(여러 판 내리 있어도 한 줄), 네트워크 0
e = Env(run_setup=False)
try:
    e.fp.clear_log()
    r1, l1 = run_tick(e, T0)
    r2, l2 = run_tick(e, T0 + 60)
    check(r1 == "off" and len(l1) == 1 and r2 == "off" and l2 == [] and e.fp.log() == [], f"키 없음: {r1} {l1} {r2} {l2}")
    mp.save_key(e.home, e.fp.key)
    r3, l3 = run_tick(e, T0 + 120)
    check(r3 == "ok" and l3 == [], f"키가 생기면 ok(로그 없음): {r3} {l3}")
finally:
    e.stop()

# 3) 꺼짐 → 로그 한 번(두 판 내리 꺼져도), 되살아남 → 한 번. 연속 실패는 간격이 늘고 10분에서 멈춘다
e = Env()
try:
    mp.save_key(e.home, e.fp.key)
    rec_a = e.room("a")
    r, logs = run_tick(e, T0)
    check(r == "ok" and logs == [] and len(e.fp.issues()) == 1, f"정상 판: {r} {logs}")
    (Path(rec_a["stateDir"]) / "stopped-at").write_text(str(T0 + 50))      # 밀 것이 생겨야 Plane 을 부른다(폴링 없음)
    e.fp.mode("503")
    r, logs = run_tick(e, T0 + 60)
    check(r == "down" and len(logs) == 1, f"꺼짐 로그 한 번: {r} {logs}")
    r, logs = run_tick(e, T0 + 90)
    check(r == "skipped" and logs == [], f"간격 안(2분 뒤까지)에는 건너뜀: {r} {logs}")
    r, logs = run_tick(e, T0 + 60 + 120)
    check(r == "down" and logs == [], f"두 판 내리 꺼져도 로그 한 번: {r} {logs}")
    t = T0 + 180
    gaps = []
    for _ in range(8):
        n = t
        while run_tick(e, n)[0] == "skipped":
            n += 10
        gaps.append(n - t); t = n
    check(max(gaps) <= 600 and gaps[-1] == 600 and gaps == sorted(gaps), f"간격 최대 10분: {gaps}")
    e.fp.mode("off")
    n = t
    while True:
        n += 10
        r, logs = run_tick(e, n)
        if r != "skipped":
            break
    check(r == "ok" and len(logs) == 1, f"되살아남 로그 한 번: {r} {logs}")
    r, logs = run_tick(e, n + 60)
    check(r == "ok" and logs == [], f"그 뒤 조용: {r} {logs}")
finally:
    e.stop()

# 4) status — 방마다 계산 상태 / Plane 상태, 불일치 수
e = Env()
try:
    mp.save_key(e.home, e.fp.key)
    e.room("a"); rb = e.room("b")
    e.sync(T0)
    nwrites = len(e.writes())
    out = cli(e, "status")
    check(out.returncode == 0 and "불일치 0" in out.stdout, f"일치: {out.returncode} {out.stdout} {out.stderr}")
    check("marina/a" in out.stdout and "할 일" in out.stdout, f"방마다 한 줄: {out.stdout}")
    (Path(rb["stateDir"]) / "turn-at").write_text(str(T0 + 50))      # 턴이 있었지만 아직 안 밀었다(CLI 는 진짜 tmux 를 봐 꺼진 방 -> 리뷰)
    out = cli(e, "status")
    check("불일치 1" in out.stdout and "review" in out.stdout and "할 일" in out.stdout, f"불일치 1: {out.stdout}")
    check(len(e.writes()) == nwrites, "status 는 쓰기 0")
finally:
    e.stop()

# 5) key-save — 환경 변수 → 파일(600), 출력에 키 없음
e = Env(run_setup=False)
try:
    secret = "plane_api_SECRETVALUE123"
    out = cli(e, "key-save", key=secret)
    f = e.home / "plane" / "api-key"
    check(out.returncode == 0 and f.read_text().strip() == secret and stat.S_IMODE(f.stat().st_mode) == 0o600, f"저장 600: {out.returncode} {out.stderr}")
    check(secret not in out.stdout and secret not in out.stderr, "출력에 키 없음")
    out = cli(e, "key-save")
    check(out.returncode != 0 and secret not in out.stdout + out.stderr, "환경 변수가 없으면 실패")
finally:
    e.stop()

# 6) sync --dry-run — POST·PATCH 0, state.json 그대로
e = Env()
try:
    mp.save_key(e.home, e.fp.key)
    e.room("a")
    before = (e.home / "plane" / "state.json").read_text()
    e.fp.clear_log()
    out = cli(e, "sync", "--dry-run")
    check(out.returncode == 0 and e.writes() == [] and (e.home / "plane" / "state.json").read_text() == before and len(e.fp.issues()) == 0,
          f"dry-run 쓰기 0: {out.returncode} {out.stderr} {e.writes()}")
    check("created" in out.stdout and "1" in out.stdout, f"요약에 만들 것 1: {out.stdout}")
    out = cli(e, "sync")
    check(out.returncode == 0 and len(e.fp.issues()) == 1, f"실제 sync 는 만든다: {out.stdout} {out.stderr}")
finally:
    e.stop()

# 7) runtimed 스레드 — primary 가 아니거나 enabled 가 아니면 안 돌고, 앞 실행이 돌면 건너뛰고, 돌면 한 판 한다
import threading, marina_runtimed as rt
def plane_threads():
    return [t for t in threading.enumerate() if t.name == "marina-plane-sync"]
def wait_threads():
    for t in plane_threads():
        t.join(10)
e = Env()
try:
    e.room("a")
    live = ROOT / "plane.json"                      # runtimed 는 MARINA_HOME(시험 격리 홈)을 읽는다
    live.write_text((e.home / "plane.json").read_text()); (ROOT / "sessions.json").write_text((e.home / "sessions.json").read_text())
    mp.save_key(ROOT, e.fp.key)
    e.fp.clear_log()
    rt._plane_sync(False); wait_threads()
    check(e.fp.log() == [], "primary 아니면 안 돎")
    rt._plane_syncing.acquire()
    try:
        rt._plane_sync(True); wait_threads()
        check(e.fp.log() == [] and plane_threads() == [], "앞 실행이 돌면 건너뜀")
    finally:
        rt._plane_syncing.release()
    live.write_text(json.dumps({"enabled": False})); rt._plane_sync(True); wait_threads()
    check(e.fp.log() == [], "enabled 아니면 안 돎")
    live.write_text((e.home / "plane.json").read_text())
    rt._plane_sync(True); wait_threads()
    check(len(e.fp.issues()) == 1, "primary+enabled 면 한 판")
    check(rt._plane_syncing.acquire(blocking=False), "끝나면 락을 놓음"); rt._plane_syncing.release()
finally:
    for n in ("plane.json", "sessions.json"):
        (ROOT / n).unlink(missing_ok=True)
    e.stop()

# 8) I5 — 예상 밖 예외·큰 fails 도 tick 이 죽지 않고 백오프, 잘못된 baseUrl 은 PlaneError
e = Env()
try:
    mp.save_key(e.home, e.fp.key)
    e.room("a")
    try:
        mp.Client("", "sumin", "k").projects()
        check(False, "I5 baseUrl 이 비면 PlaneError 여야 한다")
    except mp.PlaneError:
        check(True, "I5 baseUrl 이 비면 PlaneError")
    except Exception as ex:
        check(False, f"I5 baseUrl 이 비면 PlaneError 여야 한다: {type(ex).__name__}")
    e.fp.mode("503")
    ps._TICK[str(e.home)] = {"fails": 5000, "next": 0.0, "down": False, "nokey": False}
    try:
        r, logs = run_tick(e, T0)
        check(r == "down" and ps._TICK[str(e.home)]["next"] - T0 <= ps.BACKOFF_MAX, f"I5 fails 가 커도 오버플로 없이 상한: {r}")
    except OverflowError:
        check(False, "I5 fails 5000 에서 OverflowError")
    e.fp.mode("off")
    real_pass = ps._pass
    def boom(*a, **k):
        raise RuntimeError("예상 밖")
    ps._pass = boom
    try:
        ps._TICK[str(e.home)] = {"fails": 0, "next": 0.0, "down": False, "nokey": False}
        r, logs = run_tick(e, T0 + 100)
        check(r == "down" and ps._TICK[str(e.home)]["next"] > T0 + 100, f"I5 예상 밖 예외도 tick 이 백오프: {r}")
    finally:
        ps._pass = real_pass
finally:
    e.stop()

print("")
print("FAILED: %d" % len(fails) if fails else "PASS test-plane tick")
sys.exit(1 if fails else 0)
PY
}

section_slices() {
PYTHONPATH="$SCRIPTS:$HERE/lib" python3 "$HERE/lib/plane_slices.py"
}

secs=("$@"); [ "${#secs[@]}" -gt 0 ] || secs=(client state sync comments cards slices tick)
for s in "${secs[@]}"; do
  case "$s" in
    client|state|sync|comments|cards|slices|tick) echo "== plane: $s"; "section_$s" ;;
    *) echo "알 수 없는 섹션: $s (client|state|sync|comments|cards|slices|tick)" >&2; exit 2 ;;
  esac
done
