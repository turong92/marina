"""모도리 홈(code.sock 의 /code/home)과 방 조작 seen — test-session-say.sh 가 tasknew_checks.py 뒤에 부른다(시험 파일 수 상한).
약속: 2026-12-23-modori-home-contract.md. 앞 검사들의 방·기록에 안 섞이게 자기 임시 홈에서 돈다(방 살아 있음·쉼 판정은 가짜, 디코는 안 부른다)."""
import atexit
import datetime
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

tmp = Path(tempfile.mkdtemp(prefix="home"))
atexit.register(shutil.rmtree, tmp, True)
os.environ.update(HOME=str(tmp), MARINA_HOME=str(tmp / "marina"), CLAUDE_CONFIG_DIR=str(tmp / "claude"),
                  CODEX_HOME=str(tmp / "codex"), MARINA_MODORI_SOCKET=str(tmp / "engine.sock"))
os.environ.pop("DISCORD_STATE_DIR", None)
(tmp / "marina").mkdir()

import marina_session as ms
import marina_journal as mj
import marina_discord_bot as mb
import marina_modori_bridge as br
import marina_modori_control as mc
import marina_code_server as code

fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def rec(project, task, ch, **more):
    sd = tmp / "state" / ch
    sd.mkdir(parents=True)
    return dict({"project": project, "task": task, "channelId": ch, "stateDir": str(sd), "tmux": f"t{ch}", "noChannel": True}, **more)


recs = [rec("proj", "a", "101", title="에이 방"), rec("proj", "b", "102"), rec("proj", "c", "103"),
        rec("chat", "shopping", "201", kind="chat"), rec("chat", "secretary", "202", kind="chat"),
        rec("proj", "old", "104", archived={"at": 1})]
ms.save_sessions(recs)
(tmp / "marina" / "projects.json").write_text('{"projects": []}')
(tmp / "marina" / "discord.json").write_text(json.dumps({
    "modoriRooms": ["*", "chat/shopping", "chat/secretary", "proj/old"], "modoriOwner": "1", "projects": {}}))
sd = {r["channelId"]: Path(r["stateDir"]) for r in recs}

busy: "set[str]" = set()
ms.tmux_alive = lambda name: name[1:] in busy
mb._room_busy = lambda r: (r["channelId"] in busy, r["channelId"] in busy)

n = [0]


def line(ch, kind, text="", ago=0.0, **more):
    n[0] += 1
    out = mj.record(ch, kind, key=more.pop("key", f"k:{n[0]}"), text=text, **more)
    assert out, f"기록 안 됨: {ch} {kind}"
    if ago:
        with mj._Tx() as c:
            c.execute("UPDATE lines SET at=? WHERE id=?", (time.time() - ago, out))
    return out


def home():
    status, body = code.answer("/code/home")
    assert status == 200, (status, body)
    return body


def done_rooms():
    return [d["room"] for d in home()["done"]]


# ── 끝난 것
check({"101", "201", "202"} <= set(br._rooms()), f"채팅방도 켜져 있어야 '안 샌다' 검사가 뜻이 있다: {sorted(br._rooms())}")
empty = home()
check(empty == {"asks": [], "done": [], "recent": []}, f"빈 홈: {empty}")
line("101", "owner", "해 줘", ago=100)
a = line("101", "reply", "\n## **다 했어** — `marina_x.py` 의 [문서](http://x) 고쳤어\n\n두 번째 줄", ago=50)
line("102", "owner", "이것도", ago=40)
b = line("102", "reply", "- " + "가" * 300, ago=30)
for ch in ("201", "202", "104"):                                # 채팅방·비서·보관된 방
    line(ch, "owner", "비밀", ago=20)
    line(ch, "reply", "비밀 답", ago=10)
got = home()["done"]
check([d["room"] for d in got] == ["room-102", "room-101"], f"최신이 위, 채팅·비서·보관 빠짐: {got}")
check("비밀" not in json.dumps(home(), ensure_ascii=False), "채팅방 글이 샜다")
d = got[1]
check((d["title"], d["project"], d["line"]) == ("에이 방", "proj", str(a)), f"방 값: {d}")
check(d["text"] == "다 했어 — marina_x.py 의 문서 고쳤어", f"첫 줄·기호 뺌: {d['text']!r}")
check(got[0]["text"] == "가" * 160 and got[0]["title"] == "proj/b", f"160자: {got[0]}")
at = datetime.datetime.fromisoformat(d["at"].replace("Z", "+00:00")).timestamp()
check(abs(time.time() - 50 - at) < 5, f"at: {d['at']}")

line("103", "owner", "오래된", ago=90000)
line("103", "reply", "어제 끝", ago=87000)
check("room-103" not in done_rooms(), "24시간 지난 것")

busy.add("101")
check(done_rooms() == ["room-102"], "일하는 방은 끝난 것이 아니다")
busy.clear()
line("101", "owner", "다시", ago=5)
check(done_rooms() == ["room-102"], "형이 다시 쓰면 빠진다")
line("101", "reply", "또 했어", ago=1)
check(done_rooms() == ["room-101", "room-102"], "새 답이면 다시")


# ── seen
class Bridge(br.Bridge):
    def call(self, *a, **k):
        return 200, {"id": "h"}


bridge = Bridge()
seq = [0]


def seen(ch, value):
    seq[0] += 1
    cid = f"s{seq[0]}"
    e = {"seq": seq[0], "kind": "control", "id": cid, "clientId": cid, "op": "seen", "value": value,
         "channelId": f"room-{ch}", "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()}
    mc.accept(e, cid)
    mc.run(bridge, e, cid)
    return mc.stored(cid)


def notes():
    with mj._Tx() as c:
        return c.execute("SELECT COUNT(*) FROM lines WHERE kind='note'").fetchone()[0]


latest = [x for x in home()["done"] if x["room"] == "room-101"][0]["line"]
out = seen("101", latest)                                       # 101 은 자는 방
check(out["state"] == "ok", f"seen: {out}")
check(done_rooms() == ["room-102"], "확인한 것은 빠진다")
check(seen("101", "1")["state"] == "ok" and done_rooms() == ["room-102"], "seen 은 안 줄어든다")
for bad in ("", "abc", "-3", "1.5", "²"):
    check(seen("101", bad)["state"] == "failed", f"숫자 아닌 seen 거절: {bad!r}")
check(notes() == 0, "seen 은 대화에 줄을 안 남긴다")
line("101", "reply", "그 뒤의 답")
check(done_rooms() == ["room-101", "room-102"], "seen 보다 새 답")

# ── 답할 것
ask = {"questions": [{"question": "어느 쪽?", "multiSelect": True, "options": [{"label": "A", "description": "가"}, {"label": "B"}]},
                     {"question": "둘째?", "options": [{"label": "예"}]},
                     {"question": "셋째?", "options": [{"label": "예"}]}], "answers": [None, None, None], "msg": "m1"}
(sd["101"] / "question.json").write_text(json.dumps(ask, ensure_ascii=False))
q1 = line("101", "question", "어느 쪽?", key="q:m1:1", ago=60)
for ch in ("201", "202", "104"):
    (sd[ch] / "question.json").write_text(json.dumps(dict(ask, msg=f"m{ch}"), ensure_ascii=False))
asks = home()["asks"]
check(len(asks) == 1, f"켜진 개발 방만: {asks}")
x = asks[0]
check((x["room"], x["title"], x["project"], x["kind"], x["question"]) == ("room-101", "에이 방", "proj", "question", "어느 쪽?"), f"질문: {x}")
check(x["options"] == [{"label": "A", "description": "가"}, {"label": "B", "description": ""}], f"선택지: {x['options']}")
check((x["multi"], x["other"], x["more"], x["messageId"]) == (True, True, 2, None), f"아직 허브에 없다: {x}")
check(done_rooms() == ["room-102"], "질문이 떠 있으면 끝난 것이 아니다")
mj.mark("modori", q1, True, remote_id="hub-7")
check(home()["asks"][0]["messageId"] == "hub-7", "허브 글 id")
(sd["101"] / "question.json").write_text(json.dumps(dict(ask, answers=[[0], None, None]), ensure_ascii=False))
x = home()["asks"][0]
check((x["question"], x["more"], x["messageId"]) == ("둘째?", 1, None), f"첫 미답 질문: {x}")

# 권한 — 더 새 것이 위
(sd["102"] / "perm-abcdefabcdef.json").write_text(json.dumps({"token": "abcdefabcdef", "msg": "d1"}))
p = mj.perm_open("102", "abcdefabcdef", "Bash: rm -rf x")
mj.mark("modori", p, True, remote_id="hub-9")
asks = home()["asks"]
check([y["room"] for y in asks] == ["room-102", "room-101"], f"최신이 위: {asks}")
y = asks[0]
check((y["kind"], y["question"], y["messageId"], y["multi"], y["other"], y["more"]) == ("perm", "Bash: rm -rf x", "hub-9", False, False, 0), f"권한: {y}")
check([o["label"] for o in y["options"]] == ["허용", "거부"], f"권한 선택지: {y['options']}")
check(done_rooms() == [], "권한이 떠 있어도")
(sd["102"] / "perm-abcdefabcdef.answer").write_text("allow")
check([z["room"] for z in home()["asks"]] == ["room-101"], "답한 권한은 빠진다")

# ── 방금 시킨 것 — S25 가 쓸 모양을 읽는다
now = time.time()
mj.meta_set("modori:routes", json.dumps([{"id": "old", "text": "어제", "at": now - 90000}] +
            [{"id": f"r{i}", "text": f"일 {i}", "at": now - 10 + i, "route": {"room": "room-101"}} for i in range(6)]))
mc._put("r5","ok", "에이 방에 시켰어", "room-101")
got = home()["recent"]
check([r["id"] for r in got] == ["r5", "r4", "r3", "r2", "r1"], f"24시간·최대 5·최신 위: {got}")
check((got[0]["state"], got[0]["message"], got[0]["route"], got[0]["text"]) == ("ok", "에이 방에 시켰어", {"room": "room-101"}, "일 5"), f"값: {got[0]}")

started = time.monotonic()
home()
check(time.monotonic() - started < 1.0, "1초 안")

if fails:
    print("\n".join(fails))
    sys.exit(1)
print("home_checks ok")
