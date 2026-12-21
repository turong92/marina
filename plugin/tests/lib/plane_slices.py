"""조각 장부·CLI 시험 — test-plane.sh 의 slices 섹션이 부른다(파일 800줄 상한 때문에 본문만 여기 둔다).
방은 DISCORD_STATE_DIR 로 찾고, 장부는 <상태 폴더>/slices.json, 메모는 slices/S3.md, 이벤트는 MARINA_HOME/room-events.jsonl."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
fails = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


root = Path(tempfile.mkdtemp(prefix="slices-", dir=os.environ["MARINA_HOME"]))
home = root / "home"; home.mkdir()
sd = root / "sd" / "marina-a"; sd.mkdir(parents=True)
(home / "sessions.json").write_text(json.dumps({"sessions": [
    {"project": "marina", "task": "a", "stateDir": str(sd), "sessionId": "sid-1"}]}))


def cli(*args, state_dir=str(sd)):
    env = dict(os.environ, MARINA_HOME=str(home))
    env.pop("DISCORD_STATE_DIR", None)
    if state_dir is not None:
        env["DISCORD_STATE_DIR"] = state_dir
    return subprocess.run([sys.executable, str(SCRIPTS / "marina_slices.py"), *args], env=env, capture_output=True, text=True)


def events():
    p = home / "room-events.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def ledger():
    return json.loads((sd / "slices.json").read_text())


# 1) add — 키가 S1, S2 로 올라가고 한 줄에 키와 메모 경로, 장부·이벤트 모양
r = cli("add", "첫 조각")
check(r.returncode == 0 and r.stdout.split()[0] == "S1" and str(sd / "slices" / "S1.md") in r.stdout, f"add S1: {r}")
r = cli("add", "둘째")
check(r.stdout.split()[0] == "S2", f"키가 이어 올라감: {r.stdout}")
L = ledger()
check(L["next"] == 3 and set(L["slices"]) == {"S1", "S2"}, f"장부: {L}")
s1 = L["slices"]["S1"]
check(s1["title"] == "첫 조각" and s1["state"] == "todo" and s1["sid"] == "sid-1" and s1["note"] == ""
      and s1["createdAt"] and s1["updatedAt"], f"조각 필드: {s1}")
ev = events()
check(len(ev) == 2 and ev[0]["type"] == "slice" and ev[0]["from"] == "marina/a" and ev[0]["key"] == "S1"
      and ev[0]["title"] == "첫 조각" and ev[0]["state"] == "todo" and ev[0]["sid"] == "sid-1" and ev[0]["note"] == ""
      and isinstance(ev[0]["ts"], (int, float)), f"이벤트 모양: {ev[0]}")

# 2) set — 상태 바꾸고 --note 파일이 slices/S1.md 로 복사, 이벤트 note=본문, 3,000자 자름
note = root / "memo.md"; note.write_text("# S1 첫 조각\n결과: 끝\n")
r = cli("set", "S1", "review", "--note", str(note))
check(r.returncode == 0, f"set review: {r}")
check(ledger()["slices"]["S1"]["state"] == "review" and (sd / "slices" / "S1.md").read_text() == note.read_text(), "상태 + 메모 복사")
check(events()[-1]["state"] == "review" and events()[-1]["note"] == "# S1 첫 조각\n결과: 끝\n", f"이벤트 note=본문: {events()[-1]}")
big = root / "big.md"; big.write_text("가" * 5000)
cli("set", "S2", "working", "--note", str(big))
check(len(events()[-1]["note"]) == 3000 and len((sd / "slices" / "S2.md").read_text()) == 5000, "이벤트 note 만 3,000자에서 자름(파일은 원문)")

# 2b) add 가 찍어 준 메모 경로를 그대로 --note 로 줘도 된다(같은 파일 복사 건너뜀)
r = cli("set", "S1", "review", "--note", str(sd / "slices" / "S1.md"))
check(r.returncode == 0 and (sd / "slices" / "S1.md").read_text() == note.read_text(), f"같은 경로 --note: {r.returncode} {r.stderr}")

# 3) set 오류 — 모르는 키·모르는 상태는 exit 1 이고 이벤트를 안 남긴다
n = len(events())
r1, r2 = cli("set", "S9", "done"), cli("set", "S1", "wat")
check(r1.returncode == 1 and r2.returncode == 1 and len(events()) == n, f"모르는 키·상태: {r1.returncode} {r2.returncode}")

# 4) list — 전체와 --open(done·cancelled 뺌), 한 줄 꼴
cli("set", "S2", "done")
out = cli("list").stdout.splitlines()
check(len(out) == 2 and out[0].startswith("S1 리뷰 첫 조각 (메모: ") and out[1].startswith("S2 끝 둘째"), f"list: {out}")
out = cli("list", "--open").stdout.splitlines()
check(len(out) == 1 and out[0].startswith("S1 "), f"list --open: {out}")

# 5) 방 밖 — DISCORD_STATE_DIR 없음 / 모르는 폴더 → exit 2, '방이 아님'
for sdir in (None, str(root / "nowhere")):
    r = cli("add", "x", state_dir=sdir)
    check(r.returncode == 2 and "방이 아님" in (r.stdout + r.stderr), f"방 밖 exit 2: {sdir} {r.returncode} {r.stderr}")

# 6) 동시 add 8개 — 키가 겹치지 않는다(flock)
procs = [subprocess.Popen([sys.executable, str(SCRIPTS / "marina_slices.py"), "add", "p%d" % i],
                          env=dict(os.environ, MARINA_HOME=str(home), DISCORD_STATE_DIR=str(sd)),
                          stdout=subprocess.PIPE, text=True) for i in range(8)]
keys = [p.communicate()[0].split()[0] for p in procs]
check(len(set(keys)) == 8 and ledger()["next"] == 11 and len(ledger()["slices"]) == 10, f"동시 add 키: {sorted(keys)}")

# 7) 방 기록에 sessionId 가 없으면 sid 는 빈 문자열
sd2 = root / "sd" / "marina-b"; sd2.mkdir()
(home / "sessions.json").write_text(json.dumps({"sessions": [{"project": "marina", "task": "b", "stateDir": str(sd2)}]}))
r = cli("add", "sid 없음", state_dir=str(sd2))
check(r.returncode == 0 and json.loads((sd2 / "slices.json").read_text())["slices"]["S1"]["sid"] == "", f"sid 없음: {r}")

# --- T2: Plane 비추기 (가짜 Plane) — 조각 이벤트 한 줄 = 카드 하나, parent=지시 카드(없으면 방 카드) ---
import plane_env as pe
import marina_plane as mp
import marina_plane_sync as ps
from plane_env import T0


def sl(e, key, state, sid="sid-1", note="", ts=1.0, frm="marina/a", title=None):
    e.event(None, None, None, raw=json.dumps({"ts": ts, "type": "slice", "from": frm, "key": key,
            "title": title or "조각 " + key, "state": state, "sid": sid, "note": note}, ensure_ascii=False))

def slice_issues(e):
    return [i for i in e.fp.issues().values() if "#slice:" in (i["external_id"] or "")]

def kcheck(cond, msg):
    pe.check(cond, msg)

e = pe.Env()
e.room("a", **{"turn-at": str(T0 + 1)})
e.sync(T0 + 60)
room_card = e.state()["links"]["marina/a@%d" % (T0 - 100)]["issueId"]
e.event(None, None, None, raw=json.dumps({"ts": 1.0, "type": "new-session", "from": "marina/a", "old": "o", "new": "sid-1",
                                          "mid": "m1", "ch": "c1", "text": "첫 지시", "why": "새 지시"}, ensure_ascii=False))
sl(e, "S1", "todo")
sl(e, "S2", "working", sid="sid-none")                   # 지시 카드가 없는 sid → 방 카드가 parent
e.sync(T0 + 70)
inst = e.state()["links"]["marina/a@%d" % (T0 - 100)]["cards"]["sid-1"]["issueId"]
iss = {i["external_id"].rpartition("#")[2]: i for i in slice_issues(e)}
kcheck(set(iss) == {"slice:S1", "slice:S2"}, f"조각 카드 2장: {list(iss)}")
kcheck(iss["slice:S1"]["name"] == "S1 조각 S1" and iss["slice:S1"]["parent"] == inst, f"S1 제목·parent=지시 카드: {iss['slice:S1']}")
kcheck(iss["slice:S2"]["parent"] == room_card, "지시 카드가 없으면 parent=방 카드")
kcheck(iss["slice:S1"]["external_id"] == "marina/a@%d#slice:S1" % (T0 - 100), "external_id=<방 ext>#slice:S1")
kcheck(pe.issue_state_name(e, iss["slice:S1"]["id"]) == "할 일" and pe.issue_state_name(e, iss["slice:S2"]["id"]) == "진행 중", "처음 상태로 만듦")
lk = e.state()["links"]["marina/a@%d" % (T0 - 100)]["slices"]
kcheck(lk["S1"]["issueId"] == iss["slice:S1"]["id"] and lk["S1"]["pushed"] == "todo", f"link.slices: {lk}")

# 같은 줄을 다시 읽어도 카드가 하나(409)
st = e.state(); st["eventsOffset"] = 0; st["links"]["marina/a@%d" % (T0 - 100)].pop("slices")
(e.home / "plane" / "state.json").write_text(json.dumps(st))
e.sync(T0 + 80)
kcheck(len(slice_issues(e)) == 2, f"다시 읽어도 카드 둘: {len(slice_issues(e))}")

# 상태 PATCH + 📝 인계 댓글(줄마다 <p>, 이스케이프), 같은 note 는 다시 안 닮
sl(e, "S1", "review", note="결과: 끝\n<b>x</b> & y")
e.sync(T0 + 90)
kcheck(pe.issue_state_name(e, iss["slice:S1"]["id"]) == "리뷰", "review → 리뷰 칸")
cm = [c["comment_html"] for c in e.fp.comments() if c["issue"] == iss["slice:S1"]["id"]]
kcheck(cm == ["<p>📝 S1 인계</p><p>결과: 끝</p><p>&lt;b&gt;x&lt;/b&gt; &amp; y</p>"], f"인계 댓글: {cm}")
sl(e, "S1", "done", note="결과: 끝\n<b>x</b> & y")
e.sync(T0 + 100)
kcheck(pe.issue_state_name(e, iss["slice:S1"]["id"]) == "끝", "done → 끝 칸")
kcheck(len([c for c in e.fp.comments() if c["issue"] == iss["slice:S1"]["id"]]) == 1, "같은 note 는 댓글 다시 안 닮")

# 예산 3 미만이면 줄을 시작하지 않는다
sl(e, "S3", "todo")
e.fp.clear_log()
e.client.budget = 2
with ps._open_state(e.home, T0 + 110) as st:
    off = st["eventsOffset"]
    ps._consume_events(e.client, st, e.home, {"created": 0, "updated": 0, "comments": 0, "skipped": 0}, mp.load_config(e.home), e.recs, T0 + 110)
    kcheck(st["eventsOffset"] == off and not e.writes(), "예산 2 → 줄 시작 안 함, 오프셋 그대로")

# PlaneDown 이면 오프셋 그대로, 되살아나면 만든다
e.fp.mode("503")
r = e.sync(T0 + 120)
kcheck(r["down"] and len(slice_issues(e)) == 2, "PlaneDown → S3 못 만듦")
e.fp.mode("off")
e.sync(T0 + 130)
kcheck(len(slice_issues(e)) == 3, "되살아나면 S3 생김")

# 상태 캐시에 done 이 없으면 채운다(옛 캐시)
st = e.state()
for p in st["projects"].values():
    p["states"].pop("done", None)
(e.home / "plane" / "state.json").write_text(json.dumps(st))
sl(e, "S3", "done")
e.sync(T0 + 140)
kcheck(pe.issue_state_name(e, [i for i in slice_issues(e) if i["external_id"].endswith("S3")][0]["id"]) == "끝", "done 없는 캐시도 채워서 끝 칸")

# 방 카드가 아직 없으면(등록 대상인데 카드 없음) 줄을 미루고 오프셋을 안 옮긴다 — 400 으로 _pass 가 건너뛰게(PlaneDown 이 아님)
e.room("zz")
e.fp.mode("400")
sl(e, "S1", "todo", frm="marina/zz", ts=T0 + 150)
off = e.state()["eventsOffset"]
e.sync(T0 + 150)
kcheck(e.state()["eventsOffset"] == off and len(slice_issues(e)) == 3, "방 카드 없음 → 줄 미룸, 오프셋 그대로")
e.fp.mode("off")
e.sync(T0 + 160)
kcheck(len(slice_issues(e)) == 4 and e.state()["eventsOffset"] > off, f"방 카드가 생긴 뒤 미룬 줄 처리: {len(slice_issues(e))}")

# 상태 다시 읽기가 4xx 로 실패해도 그 줄만 건너뛰고 다음 줄은 진행한다(동기화가 멈추지 않음)
e.room("o", project="ovation")
e.sync(T0 + 170)
st = e.state()
st["projects"]["MAR"]["states"].pop("done", None)         # marina 캐시만 옛 모양 — ovation 은 멀쩡
(e.home / "plane" / "state.json").write_text(json.dumps(st))
real_states = e.client.states
def boom(pid):
    raise mp.PlaneError("HTTP 400", 400)
e.client.states = boom
sl(e, "S10", "done")
sl(e, "S1", "todo", frm="ovation/o")
r = e.sync(T0 + 180)
e.client.states = real_states
kcheck(not r.get("error") and not [i for i in slice_issues(e) if i["external_id"].endswith("S10")], f"4xx 인 줄은 건너뜀: {r}")
kcheck(e.state()["eventsOffset"] == (e.home / "room-events.jsonl").stat().st_size, "오프셋이 끝까지 감")
kcheck(any(i["external_id"].endswith("#slice:S1") and i["external_id"].startswith("ovation/o") for i in slice_issues(e)), "다음 줄(ovation)은 만들어짐")
fails.extend(pe.fails)
e.stop()

print("")
print("FAILED: %d" % len(fails) if fails else "PASS test-plane slices")
sys.exit(1 if fails else 0)
