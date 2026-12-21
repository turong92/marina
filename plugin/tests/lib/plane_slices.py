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

print("")
print("FAILED: %d" % len(fails) if fails else "PASS test-plane slices")
sys.exit(1 if fails else 0)
