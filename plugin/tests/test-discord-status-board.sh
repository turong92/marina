#!/usr/bin/env bash
# (형 2026-10-29) "상태 채널이 부실해 — 계속 하고 있냐고 물어보게 돼"
#  ① 작업 중 줄에 무슨 지시를 몇 분째 하는지·지금 하는 일·오래 조용하면 ⚠
#  ② 잠든 방은 방마다 한 줄이 아니라 링크 한 줄로(24줄이 화면을 덮었다)
#  ③ 일하던 방이 갑자기 꺼지면(16:11 tmux 서버 종료로 ovation 이 3시간 꺼져 있었는데 아무도 몰랐다) 방에 알리고 다시 켜서 잇게
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
msess new proj feat/a --no-start >/dev/null 2>&1 || { echo "FAIL: new"; exit 1; }

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$FD" <<'PY'
import datetime, json, os, sys, time
from pathlib import Path
import marina_session as ms
import marina_discord_bot as mb
import marina_discord_panel
import marina_discord_meters
import marina_board
import marina_discord_wake as mw
fd = Path(sys.argv[1])
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)
def log():
    return [json.loads(l) for l in (fd / "log.jsonl").read_text().splitlines()]
rec = ms.find_session("proj/feat/a"); sd = Path(rec["stateDir"]); ch = str(rec["channelId"])
os.environ["DISCORD_STATE_DIR"] = str(sd)
tr = sd / "t.jsonl"; tr.write_text("")

# ① 받은 지시의 첫 줄을 적어 두고, 도구를 쓸 때마다 지금 하는 일을 적는다
tag = (f'<channel source="plugin:discord:discord" chat_id="{ch}" message_id="7001" user="u" ts="x">\n'
       f'\n  ovation 설명글 규칙 1차 작업 이어서 해줘. 끝나면 dev 화면 찍어서 보여줘 그리고 전체 시험도 다시 돌려\n둘째 줄\n</channel>')
ms.hook_activity({"hook_event_name": "UserPromptSubmit", "prompt": tag, "transcript_path": str(tr)}, min_gap=0)
st = ms._activity_state(sd)
check(st.get("ask", "").startswith("ovation 설명글 규칙 1차 작업") and len(st["ask"]) <= 60 and "둘째" not in st["ask"],
      f"지시 첫 줄(60자 안): {st.get('ask')!r}")
tr.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": tag}}) + "\n")
ms.hook_activity({"tool_name": "Bash", "tool_input": {"command": "pytest -q", "description": "영향 테스트"},
                  "transcript_path": str(tr)}, min_gap=0)
st = ms._activity_state(sd)
check("테스트 중" in st.get("doing", ""), f"지금 하는 일: {st.get('doing')!r}")
check(st.get("ask", "").startswith("ovation"), "도구 훅이 지시 요약을 지우지 않는다")

def busy_row(**kw):
    r = {"ref": "proj/feat/a", "channelId": ch, "alive": True, "busy": True, "emoji": "🧪", "ctx": 30.0}
    r.update(kw); return r
def texts(comps):
    out = []
    for c in comps:
        if c.get("type") == 10: out.append(c["content"])
        for x in c.get("components") or []:
            if x.get("type") == 10: out.append(x["content"])
    return "\n".join(out)
now = time.time()
t = texts(mb.render({"usage": [], "sessions": [busy_row(ask="설명글 규칙 1차", since=now - 25 * 60, doing="🧪 테스트 중 — 영향 테스트", quiet=30)]}))
check("설명글 규칙 1차" in t and "25분째" in t and "테스트 중" in t, f"작업 중 줄에 지시·경과·지금 하는 일: {t}")
check("조용" not in t, f"방금 움직였으면 조용 표시 없음: {t}")
t = texts(mb.render({"usage": [], "sessions": [busy_row(ask="x", since=now - 3 * 3600, doing="🔧 명령 실행 중", quiet=17 * 60)]}))
check("⚠ 17분째 조용" in t and "3시간째" in t, f"오래 조용하면 ⚠ · 시간 단위: {t}")
t = texts(mb.render({"usage": [], "sessions": [busy_row()]}))
check("📝" not in t, f"모르면 안 그린다: {t}")

# ② 잠든 방은 링크 한 줄
def srow(ref, chn): return {"ref": ref, "channelId": chn, "alive": False, "busy": False, "emoji": "", "ctx": None,
                            "asking": False, "permission": False, "wakeable": True}
t = texts(mb.render({"usage": [], "sessions": [srow(f"p{i}/x", str(100 + i)) for i in range(20)]}))
sleep = t[t.index("🌙"):]
check("🌙 잠듦 20" in sleep and "<#100>" in sleep and "<#119>" in sleep, f"잠든 방 수와 링크: {sleep}")
check(sleep.count("\n") <= 3, f"방마다 한 줄이 아니라 링크 한 줄: {sleep!r}")

# ③ 일하던 방이 marina 가 내리지 않았는데 꺼지면 → 방에 알리고 다시 켠다
resumed = []
marina_discord_panel._spawn_bg = lambda f: f()
ms.tmux_alive = lambda name: False         # 픽스처 방의 실제 tmux 와 무관하게 '꺼짐'으로

mw._resume_interrupted = lambda r, now, text=ms.RESUME_TEXT: resumed.append((r["channelId"], text)) or True
mem = {}
alive_row = {"ref": "proj/feat/a", "channelId": ch, "alive": True, "busy": False, "bg": True}
dead_row = dict(alive_row, alive=False, bg=False)
marina_discord_panel.crash_tick([alive_row], mem, now)
n = len(log())
marina_discord_panel.crash_tick([dead_row], mem, now + 5)
check(not resumed, "잠깐(유예 안) 꺼진 건 아직 판단하지 않는다")
marina_discord_panel.crash_tick([dead_row], mem, now + 30)
check(resumed and resumed[0][0] == ch and "갑자기 꺼졌" in resumed[0][1], f"다시 켜서 이어서 하게: {resumed}")
posts = [x for x in log()[n:] if x["m"] == "POST" and x["p"] == f"/channels/{ch}/messages"]
check(posts and "갑자기 꺼졌" in posts[-1]["b"]["content"], f"방에 알림: {[p['b'] for p in posts]}")
marina_discord_panel.crash_tick([dead_row], mem, now + 120)
check(len(resumed) == 1, "한 번만")

# marina 가 내린 방(멈춤·재시작·쉼)은 건드리지 않는다
resumed.clear(); mem.clear()
marina_discord_panel.crash_tick([alive_row], mem, now)
ms.tmux_stop(str(rec["tmux"]))            # 떠 있지 않아도 내린 기록은 남는다
marina_discord_panel.crash_tick([dead_row], mem, now + 5); marina_discord_panel.crash_tick([dead_row], mem, now + 60)
check(not resumed, f"marina 가 내린 방은 그대로: {resumed}")
# 쉬던 방이 꺼진 건 알리지 않는다(글이 오면 깨어난다)
resumed.clear(); mem.clear(); n = len(log())
marina_discord_panel.crash_tick([dict(alive_row, bg=False)], mem, time.time() + 1000)
marina_discord_panel.crash_tick([dead_row], mem, time.time() + 2000); marina_discord_panel.crash_tick([dead_row], mem, time.time() + 2100)
check(not resumed and not [x for x in log()[n:] if x["m"] == "POST"], "쉬던 방은 조용히")
# (리뷰 I1) 디스코드에서 오지 않은 턴(이어받기·터미널)은 지난 지시를 보여 주지 않고, 조용함은 이번 턴 시작부터 잰다
(sd / "turn-at").write_text(str(time.time() - 120))
st = ms._activity_state(sd); st["since"] = time.time() - 3 * 3600; ms._write_json(sd / "activity.json", st)
os.utime(sd / "activity-at", (time.time() - 3 * 3600, time.time() - 3 * 3600))
info = marina_board._turn_info(ms._activity_state(sd), sd)
check(not info["ask"] and not info["doing"] and abs(time.time() - info["since"] - 120) < 5, f"지난 지시 버림·이번 턴 시작: {info}")
check(info["quiet"] < 200, f"조용함은 이번 턴부터: {info['quiet']}")
# (리뷰 I2) 작업 줄이 많고 길어도 한 메시지 4000자 안
long = [busy_row(ref=f"p{i}/x", channelId=str(500 + i), ask="가" * 60, since=now - 600, doing="🔧 " + "나" * 60, quiet=900,
                 tasks=[{"kind": "agent", "id": f"a{j}", "name": "n", "desc": "다" * 50, "state": "run"} for j in range(4)]) for i in range(12)]
long += [srow(f"s{i}/x", str(900000000000000000 + i)) for i in range(30)]
comps = mb.render({"usage": [], "sessions": long})
check(mb._chars(comps) + 200 <= 4000, f"글자 수 한도: {mb._chars(comps)}")
# (리뷰 M1·I3) 유예는 처음 꺼진 걸 본 때부터 · 다시 켜기는 루프 밖에서(spawn)
resumed.clear(); mem.clear(); spawned = []
marina_discord_panel._spawn_bg = lambda f: spawned.append(f)
t0 = time.time() + 5000
marina_discord_panel.crash_tick([alive_row], mem, t0)
marina_discord_panel.crash_tick([dead_row], mem, t0 + 100)
check(not spawned, "루프가 오래 멈춘 뒤 처음 본 꺼짐은 바로 판단하지 않는다")
marina_discord_panel.crash_tick([dead_row], mem, t0 + 130)
check(len(spawned) == 1 and not resumed, f"다시 켜기는 루프 밖으로: {spawned}")
spawned[0](); check(len(resumed) == 1, "넘긴 일이 다시 켠다")
ms.tmux_alive = lambda name: True; resumed.clear(); mem.clear(); spawned.clear()
marina_discord_panel.crash_tick([alive_row], mem, t0); marina_discord_panel.crash_tick([dead_row], mem, t0 + 1); marina_discord_panel.crash_tick([dead_row], mem, t0 + 30)
n = len(log()); spawned[0]()
check(not resumed and not [x for x in log()[n:] if x["m"] == "POST"], "그사이 다시 떴으면 켜지도 알리지도 않는다(리뷰 M2)")
# (리뷰 M4) 목록에서 빠진 방은 잊는다
marina_discord_panel.crash_tick([], mem, t0 + 200); check(not mem, f"빠진 방 정리: {mem}")
# board.json — 일함·질문 대기·하위 에이전트 있음(+잠든 방은 빠짐)이 모도리 tasks.json 모양으로 써진다
bj_now = time.time()
bj = {"sessions": [
    busy_row(ref="p/work", channelId="11", ask="작업 지시", since=bj_now - 60, doing="🔧 테스트 중", quiet=5.0, tasks=[]),
    {"ref": "p/ask", "channelId": "12", "alive": True, "busy": False, "bg": False, "asking": True, "permission": False, "tasks": []},
    {"ref": "p/team", "channelId": "13", "alive": True, "busy": False, "bg": True, "asking": False, "permission": False,
     "tasks": [{"kind": "agent", "id": "a1", "desc": "조사", "role": "researcher", "state": "work"},
               {"kind": "shell", "id": "s1", "desc": "빌드"}]},
    {"ref": "p/idle", "channelId": "15", "alive": True, "busy": False, "bg": False, "asking": False, "permission": False,
     "tasks": [{"kind": "agent", "id": "i1", "desc": "쉬는 에이전트", "state": "rest"}]},
    srow("p/sleep", "14")]}
marina_board.write_board(bj)
bf = json.loads((ms.marina_home() / "board.json").read_text())
by = {s["id"]: s for s in bf["sessions"]}
check(bf["staleMinutes"] == 2 and set(by) == {"room:p-work", "room:p-ask", "room:p-team", "room:p-team-agent:a1", "room:p-idle", "room:p-idle-agent:i1"},
      f"board.json 줄(잠든 방·셸은 줄이 아니다): {sorted(by)}")
check(by["room:p-work"]["state"] == "working" and by["room:p-work"]["title"] == "작업 지시"
      and by["room:p-work"]["progress"] == "🔧 테스트 중" and by["room:p-work"]["assignee"] == "p/work", f"일하는 방: {by.get('room:p-work')}")
check(by["room:p-ask"]["state"] == "needs_input" and by["room:p-team"]["state"] == "waiting", "질문 대기=needs_input · 하위 에이전트=waiting")
check(by["room:p-team-agent:a1"]["parent"] == "room:p-team" and by["room:p-team-agent:a1"]["assignee"] == "researcher"
      and by["room:p-team-agent:a1"]["state"] == "working", f"하위 에이전트 줄: {by.get('room:p-team-agent:a1')}")
check(by["room:p-idle"]["state"] == "done", f"쉬는 하위 에이전트만 있는 방은 done(#상태 그림과 같다): {by['room:p-idle']['state']}")
_last = marina_board.board_json({"sessions": [
    {"ref": "p/rest", "alive": True, "busy": False, "lastAsk": "지난 지시", "lastWork": bj_now - 9000, "company": "claude",
     "crew": [{"id": "z", "name": "z", "state": "rest"}]}]}, now=bj_now)["sessions"]
check(_last[0]["title"] == "지난 지시" and _last[1]["updatedAt"] == _last[0]["updatedAt"] == marina_board._iso(bj_now - 9000),
      f"쉬는 방은 마지막 지시가 제목 · 쉬는 에이전트의 시각은 방이 마지막으로 일한 때: {_last}")
check(not (ms.marina_home() / "board.json.tmp").exists(), "임시 파일은 rename 으로 사라진다")
# 모도리 허브 규칙: id 는 [A-Za-z0-9_:-]{1,80}(하나라도 어기면 목록 전체를 버림), 시각은 RFC3339 글자, tasks 배열
import re as _re
check(all(_re.fullmatch(r"[A-Za-z0-9_:-]{1,80}", s["id"]) for s in bf["sessions"]) and bf["tasks"] == [], f"모도리 id 규칙: {sorted(by)}")
check(by["room:p-team-agent:a1"]["parent"] == "room:p-team" and by["room:p-work"]["ref"] == "p/work", "부모·원래 이름")
_iso = by["room:p-work"]["updatedAt"]
check(isinstance(_iso, str) and _iso.endswith("Z") and datetime.datetime.fromisoformat(_iso.replace("Z", "+00:00")).timestamp() > bj_now - 5
      and isinstance(by["room:p-work"]["startedAt"], str) and isinstance(by["room:p-work"]["progressAt"], str), f"시각은 ISO 글자: {by['room:p-work']}")
_long = "room:" + "x" * 90
check(len(marina_board._board_id("room:" + "가" * 100, set())) == 80 and marina_board._board_id(_long + "a", set()) != marina_board._board_id(_long + "b", set()),
      "긴 id 는 80자·끝만 달라도 해시로 안 겹침")
_u: set = set()
_ids = [marina_board._board_id(x, _u) for x in ("a-2", "a", "a", "a", "a/b", "a-b")]
check(len(set(_ids)) == len(_ids), f"번호를 붙인 id 도 기존 id 와 안 겹친다: {_ids}")
dup = marina_board.board_json({"sessions": [
    {"ref": "p/two", "alive": True, "busy": True, "ask": "  ", "tasks": [
        {"kind": "agent", "id": "lead", "desc": "가"}, {"kind": "agent", "id": "lead", "desc": "나"}, {"kind": "agent", "id": "lead-2", "desc": " "}]},
    {"ref": "p-two", "alive": True, "busy": True, "tasks": [{"kind": "agent", "id": "x", "desc": "자식"}]}]})["sessions"]
dby = {s["id"]: s for s in dup}
check(len(dby) == 6 and all(s["title"].strip() for s in dup), f"같은 이름 하위 에이전트·비슷한 방 이름도 id 가 안 겹치고 빈 제목 없음: {[(s['id'], s['title']) for s in dup]}")
_child = [s for s in dup if s["title"] == "자식"][0]
check(dby[_child["parent"]]["ref"] == "p-two", f"겹쳐 번호가 붙은 방의 자식은 그 방을 부모로: {_child}")
check(marina_board._iso(float("nan")) is None and marina_board._iso(float("inf")) is None, "nan·inf 시각은 비운다")
mws = Path(os.environ["MODORI_WORKSPACE"])
check(not mws.exists(), "모도리 작업 폴더가 없으면 만들지 않는다")
(mws / "data").mkdir(parents=True)
(mws / "data/tasks.json").write_text(json.dumps({"tasks": [{"id": "t1", "title": "비서 할 일"}], "archivedIds": ["z"], "sessions": []}))
marina_board.write_board(bj)
md = json.loads((mws / "data/tasks.json").read_text())
check(md["sessions"] == bf["sessions"][:0] + json.loads((ms.marina_home() / "board.json").read_text())["sessions"] and md["staleMinutes"] == 2
      and md["tasks"] == [{"id": "t1", "title": "비서 할 일"}] and md["archivedIds"] == ["z"]
      and json.loads((mws / "extensions/tasks.json").read_text())["surfaces"][0]["kind"] == "tasks",
      f"모도리 작업 폴더가 있으면 sessions 만 바꾸고 다른 작성자 칸은 두며 확장 등록: {list(md)}")
# (리뷰 I1) 렌더가 안 돌아도(모든 방이 쉼) Loop 가 30초마다 board.json 을 새로 쓴다 — 안 쓰면 화면이 2분 뒤 전부 낡았다고 본다
bpath = ms.marina_home() / "board.json"
bpath.unlink()
snaps = []
marina_board.snapshot = lambda full=True, board_only=False: (full and snaps.append((full, board_only))) or {"anyBusy": False, "sessions": []}
marina_discord_panel.panel_tick = lambda last, now: last; marina_discord_panel.forum_archive_tick = lambda last, now: last
mb.should_render = lambda *a, **k: False; ms.reconcile_gone = lambda now: []
lp = mb.Loop(); lp.last_words = time.time() + 10 ** 6      # 30초 묶음(계정·failover 등)은 이 시험과 무관
lp.view(5000.0)
check(bpath.exists(), "렌더가 안 돌아도 board.json 이 써진다")
bpath.unlink(); lp.view(5010.0)
check(not bpath.exists(), "30초 안에는 다시 쓰지 않는다")
lp.view(5031.0)
check(bpath.exists(), "30초 뒤에는 다시 쓴다")
# (리뷰 I1) 렌더하는 판은 snapshot 을 한 번만 구해 board.json 과 #상태가 같이 쓴다 — 쉬는 판의 board 용은 사용량·원격 박스 ssh 를 안 도는 board_only
rendered = []
marina_discord_meters.dashboard_tick = lambda st, snap=None, codex=False: rendered.append(snap)
mb.should_render = lambda *a, **k: True
snaps.clear(); bpath.unlink(); lp.view(5100.0)
check(len(snaps) == 1 and snaps[0] == (True, False) and len(rendered) == 2 and rendered[0] is rendered[1] and rendered[0] is not None and bpath.exists(),
      f"렌더 판은 full snapshot 한 번을 board·#상태(클로드·코덱스)가 같이 쓴다: {snaps} {len(rendered)}")
mb.should_render = lambda *a, **k: False
snaps.clear(); lp.view(5131.0)
check(snaps == [(True, True)], f"쉬는 판의 board 용 수집은 board_only: {snaps}")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY

# ── 마을 칸(계약 2026-12-22): 회사·모델·에포트·역할·부모·moves, 그리고 바뀌면 몇 초 안에 쓰기 ──
rm -f "$MARINA_HOME/board.json"
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import datetime, json, os, subprocess, sys, time
from pathlib import Path
import marina_session as ms
import marina_discord_bot as mb
import marina_discord_panel
import marina_discord_meters
import marina_board
import marina_board_agents
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)
events = Path(os.environ["ROLE_EVENTS"]); assert str(events).startswith(os.environ["MARINA_HOME"])
home = Path(os.environ["MARINA_HOME"])
sid = "feedfeed-0000-1111-2222-333344445555"
ms.save_sessions([dict(x, sessionId=sid) if x.get("task") == "feat/a" else x for x in ms.load_sessions()])
rec = ms.find_session("proj/feat/a"); sd = Path(rec["stateDir"]); name = rec["tmux"]
mb._session_born = lambda n: 0.0
marina_board.claude_usage = lambda: []
tr = ms.transcript_path(Path(rec["root"]), sid); tr.parent.mkdir(parents=True, exist_ok=True)
sub = tr.parent / sid / "subagents"; sub.mkdir(parents=True)
base = ms._tmux_base()
HEAD = "✻ Worked\n────\n❯ \n────\n  ⏵⏵ bypass · ← for agents\n"
def pane(*rows):
    text = HEAD + ("  ⏺ main\n" + "".join(f"  ◯ {r}\n" for r in rows) if rows else "")
    subprocess.run(base + ["kill-session", "-t", name], capture_output=True)
    subprocess.run(base + ["new-session", "-d", "-s", name, "sh", "-c", f"printf '{text}'; exec cat"], check=True)
    time.sleep(0.5)
def stamp(t): return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
def epoch(s): return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
def said(model, effort, **kw):
    return dict({"type": "assistant", "effort": effort, "message": {"role": "assistant", "model": model, "content": []}}, **kw)
def jl(path, *rows): path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
def rows(): return marina_board.board_json(marina_board.snapshot(board_only=True))
def room(b): return next(s for s in b["sessions"] if s["id"] == "room:proj-feat-a")
def agents(b): return {s["id"]: s for s in b["sessions"] if s.get("parent")}
RID = "room:proj-feat-a"

# 1) 방 줄 — 기록의 마지막 실제 답(가짜·곁가지 줄은 건너뜀)
pane()
jl(tr, {"type": "user", "message": {"role": "user", "content": "hi"}})
r = room(rows())
check(r.get("company") == "claude" and r.get("role") == "lead" and r.get("project") == "proj" and r.get("room") == "feat/a", f"방 회사·역할·프로젝트: {r}")
check(not r.get("model") and not r.get("effort"), f"기록이 없으면 모델·에포트를 지어내지 않는다: {r}")
jl(tr, said("claude-sonnet-5-6", "low"), said("claude-opus-5-6", "high"), said("<synthetic>", "low"), said("claude-haiku-5", "low", isSidechain=True))
r = room(rows())
check(r.get("model") == "claude-opus-5-6" and r.get("effort") == "high", f"방 모델·에포트: {r.get('model')} {r.get('effort')}")

# 9) 쉬는 방 updatedAt = 마지막으로 일한 때, progressAt = 지금
worked = time.time() - 3600
for n in ("turn-at", "stopped-at", "activity-at"):
    (sd / n).write_text(str(worked - 60 if n == "turn-at" else worked)); os.utime(sd / n, (worked, worked))
(sd / "question.json").unlink(missing_ok=True)
r = room(rows())
check(r["state"] == "done" and abs(epoch(r["updatedAt"]) - worked) < 2, f"쉬는 방 updatedAt: {r['state']} {r['updatedAt']}")
check(time.time() - epoch(r["progressAt"]) < 10 and not r.get("turnStartedAt"), f"progressAt 은 지금: {r}")

# 3) 도는 에이전트 — 화면 줄과 기록이 한 줄로
T0 = time.time() - 200
def agent(aid, desc, *lines, age=0, **meta):
    jl(sub / f"agent-{aid}.jsonl", {"type": "user", "timestamp": stamp(T0), "message": {"role": "user", "content": "go"}}, *lines)
    (sub / f"agent-{aid}.meta.json").write_text(json.dumps(dict({"description": desc, "agentType": "developer", "model": "sonnet"}, **meta), ensure_ascii=False))
    if age: os.utime(sub / f"agent-{aid}.jsonl", (time.time() - age, time.time() - age))
def ev(**kw): return json.dumps(dict({"ev": "start", "session": sid}, **kw), ensure_ascii=False)
agent("adev1", "마을 칸 싣기", said("claude-sonnet-5-6", "medium"))
events.write_text(ev(ts=T0 - 5, agent="adev1", role="developer", type="developer", model="sonnet", effort="medium", parent="") + "\n"
                  + ev(ts=T0 + 90, agent="adev1", role="developer", type="developer", model="sonnet", effort="medium", parent="") + "\n")
pane("developer  Writing tests 1m 52s · ↓ 3k tokens")
a = agents(rows())
check(list(a) == [RID + "-agent:adev1"], f"화면 줄과 기록은 한 줄: {list(a)}")
one = a.get(RID + "-agent:adev1") or {}
check(one.get("company") == "claude" and one.get("model") == "claude-sonnet-5-6" and one.get("effort") == "medium" and one.get("role") == "developer",
      f"에이전트 회사·모델·에포트·역할: {one}")
check(one.get("project") == "proj" and one.get("room") == "feat/a" and one.get("parent") == RID and one.get("title") == "마을 칸 싣기"
      and one.get("progress") == "Writing tests · 1분" and one.get("state") == "working", f"에이전트 방·부모·제목·진행: {one}")
check(one.get("startedAt") and abs(epoch(one["startedAt"]) - (T0 - 5)) < 1, f"시작은 처음 start 이벤트: {one.get('startedAt')}")

# 6) 5분 넘게 조용해도 화면에 있으면 같은 id
agent("adev1", "마을 칸 싣기", said("claude-sonnet-5-6", "medium"), age=900)
a = agents(rows())
check(list(a) == [RID + "-agent:adev1"], f"조용한 에이전트도 같은 id: {list(a)}")

# 4·5·7·8) 끝난 것은 빠짐 · 짝 없는 화면 줄은 남음 · 손자의 부모 · 이벤트 없는 에이전트
agent("adev1", "마을 칸 싣기", said("claude-sonnet-5-6", "medium"))
agent("adone", "끝난 일", {"type": "assistant", "message": {"model": "claude-sonnet-5-6", "stop_reason": "end_turn", "content": []}})
agent("akid", "손자 일", parentAgentId="adev1", agentType="researcher")
pane("developer  Writing tests", "mystery-9  Reading files")
a = agents(rows())
check(set(a) == {RID + "-agent:adev1", RID + "-agent:akid", RID + "-agent:mystery-9"}, f"끝난 것은 빠지고 짝 없는 화면 줄은 남는다: {sorted(a)}")
kid = a.get(RID + "-agent:akid") or {}
check(kid.get("parent") == RID + "-agent:adev1" and kid.get("role") == "researcher" and kid.get("model") == "sonnet" and not kid.get("effort"),
      f"손자 부모·이벤트 없으면 지정 이름만: {kid}")
check(kid.get("startedAt") and abs(epoch(kid["startedAt"]) - T0) < 1, f"이벤트 없으면 기록 첫 줄 시각: {kid.get('startedAt')}")
ghost = a.get(RID + "-agent:mystery-9") or {}
check(ghost.get("title") == "mystery-9" and ghost.get("progress") == "Reading files", f"화면에서만 본 것은 이름이 제목, 문구가 진행: {ghost}")
check(ghost.get("parent") == RID and not ghost.get("model") and not ghost.get("startedAt"), f"화면에서만 본 것은 모르는 칸을 비운다: {ghost}")

# 4-1) 같은 역할 둘 — 최근에 움직인 순서가 아니라 경과 시간으로 짝짓는다
def runs(*evs): events.write_text("".join(ev(**dict({"role": "developer", "type": "developer", "effort": "medium", "parent": ""}, **e)) + "\n" for e in evs))
def clear():
    for f in sub.glob("agent-*"): f.unlink()
P = RID + "-agent:"
clear(); now = time.time()
agent("atwo1", "첫째 일", said("claude-sonnet-5-6", "medium")); agent("atwo2", "둘째 일", said("claude-sonnet-5-6", "medium"), age=30)
runs({"ts": now - 600, "agent": "atwo2"}, {"ts": now - 300, "agent": "atwo1"})
pane("developer  Old one 10m 1s · ↓ 3k tokens", "developer  New one 5m 1s · ↓ 3k tokens idle")
a = agents(rows())
check(set(a) == {P + "atwo1", P + "atwo2"} and a[P + "atwo2"].get("progress") == "Old one · 10분" and a[P + "atwo2"]["state"] == "working"
      and a[P + "atwo1"]["state"] == "done", f"같은 역할 둘은 경과 시간으로: {a}")

# 4-2) 끝남 알림 뒤에 이어 쓴 에이전트 — 같은 id, 처음 시작 시각
clear(); now = time.time()
note = {"type": "user", "message": {"role": "user", "content": "<task-notification>\n<task-id>ares</task-id>\n<status>completed</status>\n</task-notification>"}}
jl(tr, said("claude-opus-5-6", "high"), note)
check("ares" in marina_board_agents._scan_tasks(tr)[1], "준비: 끝남 알림이 읽힌다")
agent("ares", "이어 쓴 일", said("claude-sonnet-5-6", "medium"))
runs({"ts": now - 900, "agent": "ares"}, {"ev": "stop", "ts": now - 400, "agent": "ares"}, {"ts": now - 65, "agent": "ares"})
for shown in ((), ("developer  Fixing review 1m 5s · ↓ 3k tokens",)):
    pane(*shown); a = agents(rows()); one = a.get(P + "ares") or {}
    check(list(a) == [P + "ares"] and one.get("title") == "이어 쓴 일" and abs(epoch(one["startedAt"]) - (now - 900)) < 1, f"이어 쓴 에이전트 {shown}: {a}")
runs({"ts": now - 900, "agent": "ares"}, {"ev": "stop", "ts": now - 400, "agent": "ares"})
pane(); check(not agents(rows()), "이어 쓰지 않은 끝난 것은 빠진다")

# 4-3) 옛 기록은 역할만 같다고 되살아나지 않는다
clear(); now = time.time()
agent("aold", "어제 끊긴 일", said("claude-sonnet-5-6", "medium"), age=80000)
runs({"ts": now - 86400, "agent": "aold"})
pane("developer  Starting 5s · ↓ 1k tokens")
a = agents(rows()); one = a.get(P + "developer") or {}
check(list(a) == [P + "developer"] and one.get("title") == "developer" and one.get("progress") == "Starting" and one.get("role") == "developer", f"옛 기록: {a}")

# 비밀 모양은 가린다
pane("developer  Using ghp_abcdefghijklmnopqrstuvwxyz0123456789 now")
check("ghp_abc" not in json.dumps(rows(), ensure_ascii=False), "진행 문구의 토큰 모양은 가린다")
jl(tr, {"type": "assistant", "message": "깨진 줄"}, said("claude-opus-5-6", "high"), {"type": "assistant", "message": "깨진 줄"})
import marina_engine_claude
check(marina_engine_claude.answered_by(rec)["model"] == "claude-opus-5-6", "깨진 줄은 건너뛴다")
marina_engine_claude._answers.clear()
jl(tr, said("claude-opus-5-6", "high"), {"type": "user", "message": {"role": "user", "content": "x" * 1_500_000}})
check(marina_engine_claude.answered_by(rec)["model"] == "claude-opus-5-6", "마지막 답 뒤에 큰 그림이 있어도 찾는다")
jl(tr, said("claude-opus-5-6", "high"))

# 10) moves — 편지(내용 없음)·상자
clear()
agent("adev1", "마을 칸 싣기", said("claude-sonnet-5-6", "medium")); agent("akid", "손자 일", parentAgentId="adev1", agentType="researcher")
runs({"ts": T0 - 5, "agent": "adev1"}, {"ts": T0 + 90, "agent": "adev1"})
pane("developer  Writing tests")
log = home / "room-events.jsonl"
NOW = time.time()
jl(log, {"ts": NOW - 50, "type": "room-send", "from": "proj/feat/a", "to": "proj/other", "body": "비밀 내용", "how": "delivered"},
   {"ts": NOW - 45, "type": "room-send", "from": "터미널", "to": "proj/feat/a"}, {"ts": NOW - 3600, "type": "room-send", "from": "proj/feat/a", "to": "proj/other"},
   {"ts": NOW - 40, "type": "new-session", "from": "proj/feat/a"})
with log.open("a") as fh: fh.write("{broken\n" + json.dumps({"ts": "nan?", "type": "room-send", "from": "a", "to": "b"}) + "\n")
b1, b2 = rows(), rows()
mv = b1["moves"]
letters = [m for m in mv if m["kind"] == "letter"]
check(len(letters) == 1 and letters[0]["from"] == RID and letters[0]["to"] == "room:proj-other" and letters[0]["id"].startswith("letter:"), f"편지: {letters}")
check("비밀" not in json.dumps(b1["moves"], ensure_ascii=False) and set(letters[0]) == {"id", "at", "kind", "from", "to"}, "내용은 싣지 않는다")
boxes = {m["to"]: m for m in mv if m["kind"] == "box"}
check(boxes.get(RID + "-agent:adev1", {}).get("from") == RID and boxes.get(RID + "-agent:akid", {}).get("from") == RID + "-agent:adev1", f"상자: {boxes}")
check(abs(epoch(boxes[RID + "-agent:adev1"]["at"]) - (T0 - 5)) < 1 and [m["at"] for m in mv] == sorted(m["at"] for m in mv), f"오래된 것부터: {mv}")
check(b1["moves"] == b2["moves"], "같은 일은 같은 id")
jl(log, *[{"ts": NOW - 100 + i, "type": "room-send", "from": "proj/feat/a", "to": "proj/other", "how": "queued"} for i in range(30)])
mv = rows()["moves"]
check(len(mv) == 20 and mv[-1]["at"] >= mv[0]["at"], f"최근 20개까지: {len(mv)}")
mws = Path(os.environ["MODORI_WORKSPACE"]); (mws / "data").mkdir(parents=True, exist_ok=True)
marina_board.write_board(marina_board.snapshot(board_only=True))
check(json.loads((mws / "data/tasks.json").read_text())["moves"] == json.loads((home / "board.json").read_text())["moves"], "모도리에도 moves")

# 11) 바뀌면 다음 판(4초)에 바로 쓴다
marina_discord_panel.panel_tick = lambda last, now: last; marina_discord_panel.forum_archive_tick = lambda last, now: last
mb.should_render = lambda *a, **k: False; ms.reconcile_gone = lambda now: []
pane()
for f in sub.glob("agent-*"): f.unlink()
lp = mb.Loop(); lp.last_words = time.time() + 10 ** 6
bpath = home / "board.json"
t = [5000.0]
def tick(step=11):
    t[0] += step
    bpath.unlink(missing_ok=True); lp.view(t[0])
    return bpath.exists()
tick()
check(not tick(), "바뀐 게 없으면 다시 쓰지 않는다")
with events.open("a") as fh: fh.write(ev(ts=time.time(), agent="azz") + "\n")
check(tick(), "에이전트 시작·끝(역할 이벤트) → 바로")
check(not tick(), "한 번만")
with log.open("a") as fh: fh.write(json.dumps({"ts": time.time(), "type": "room-send", "from": "proj/feat/a", "to": "proj/other"}) + "\n")
check(tick(), "방끼리 보낸 말 → 바로")
with events.open("a") as fh: fh.write(ev(ts=time.time(), agent="azy") + "\n")
check(not tick(4) and not tick(4) and tick(4), "10초 안에는 모았다가 한 번에")
(sd / "question.json").write_text("{}")
check(tick(4), "질문 상태 → 기다리지 않고 바로")
(sd / "question.json").unlink(); check(tick(4), "질문이 풀려도 바로")
agent("anew", "새 에이전트"); mb.Loop.view(lp, t[0] + 11); t[0] += 11      # 첫 기록은 '도는 중' 판정도 바꾼다 — 그건 여기서 지난다
time.sleep(0.05); agent("anew2", "또 새 에이전트")
check(tick(), "하위 에이전트 기록이 생김 → 바로")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
echo "PASS test-discord-status-board"
