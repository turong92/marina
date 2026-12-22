"""방 조작 리뷰 지적(S22) — control_checks.py 가 끝에서 같은 이름공간으로 이어 실행한다."""
import fcntl
import threading
import time

import marina_discord_bot as mb
import marina_discord_wake as mw
import marina_tmux

sd = Path(room()["stateDir"])

# C-1: 켜진 방의 계정 — 3분짜리 강제 재시작이 아니라 쉴 때까지 미룬다
alive[0] = True
blockers[:] = ["예약 기다림"]
calls.clear()
mc.mds._spawn_account_restart = lambda ref: calls.append(("spawn", ref))
ms.running_account = lambda s: "b"
got = send(event("a1", "account", "a"))
check(got.get("state") == "ok" and ms.account_of(sd) == "a" and "쉬는 대로" in got.get("message", ""), f"C-1 계정: {got}")
mc.apply_pending(b)
check(not [c for c in calls if c[0] in ("spawn", "restart")], f"C-1 일하는 중 끊음: {calls}")
blockers.clear()
mc.apply_pending(b)
check([c for c in calls if c[0] in ("spawn", "restart")] == [("restart", ["proj/feat/a"])], f"C-1 쉬면 한 번: {calls}")
real_set = ms.set_account


def broken_set(s, name):
    raise ms.SessionError("계정 파일을 못 써")


ms.set_account = broken_set
got = send(event("a2", "account", "b"))
check(got.get("state") == "failed" and "못 써" in got.get("message", ""), f"C-1 실패를 버림: {got}")
ms.set_account = real_set

# I-4: 잠금 안에서 끄기 직전에 다시 확인
mw._spawn_settle = lambda *a, **k: None
ms.tmux_stop = lambda name: calls.append(("kill", name))
ms.cmd_start = lambda ref, **kw: calls.append(("start", ref)) or ([ref], [])
mdr.force_restart = real_force
answers = []
mdr.restart_blockers = lambda rec: answers.pop(0) if answers else list(blockers)
calls.clear()
send(event("r1", "model", "opus"))
answers[:] = [[], [], ["방금 메시지·작업 기록이 움직임"]]     # apply 의 확인·force 의 기록용까지는 비었고, 끄기 직전에 글이 들어왔다
mc.apply_pending(b)
check(not [c for c in calls if c[0] == "kill"] and mc._pending(), f"I-4 방금 들어간 글을 끊음: {calls}")
answers.clear()
mc.apply_pending(b)
check([c[0] for c in calls] == ["kill", "start"] and not mc._pending(), f"I-4 다음 번에 다시 띄움: {calls}")
calls.clear()
blockers[:] = ["작업 중"]
done, failed = mdr.force_restart(["proj/feat/a"])          # 사람이 시킨 강제 재시작은 그대로 무시한다
check(done == ["proj/feat/a"] and [c[0] for c in calls] == ["kill", "start"], f"I-4 강제 재시작의 뜻: {done} {failed} {calls}")
blockers.clear()
mdr.restart_blockers = lambda rec: list(blockers)

# I-4: 통이 올린 형의 글은 방 기록에 실제로 있을 때만 뺀다
tr = home / "i4.jsonl"
posts = []
for n, mid in enumerate(("7000001", "7000002", "7000003", "7000004", "")):
    did = str(8000001 + n)
    mj.record(ch, "owner", key=f"t:i4-{n}", text="x", origin="modori", discord_id=did, data={"mid": mid} if mid else None)
    posts.append({"id": did, "content": "x", "author": {"id": "1"}})
tag = '<channel source="plugin:discord:discord" chat_id="%s" message_id="%s" user="형"> x </channel>'
tr.write_text(json.dumps({"type": "user", "message": {"content": tag % (ch, "7000002")}}) + "\n"
              + json.dumps({"type": "queue-operation", "operation": "enqueue", "content": tag % (ch, "7000003")}) + "\n")
keep = (mw.allow_list, mw.base_id, mw._ok, mb._session_transcript)
mw.allow_list, mw.base_id, mw._ok = lambda rec: set(), lambda rec: "1", lambda m, allow, seen, bots: True
mb._session_transcript = lambda rec: tr
mw._save_woke(sd, delivered=["7000004"])


class Dc:
    def get_messages(self, c, after):
        return list(posts) if c == ch else []


got_ids = [m["id"] for m in mw.missed(room(), Dc(), 0.0)[0]]
check(got_ids == ["8000001", "8000003"], f"I-4 echo: {got_ids}")
mw.allow_list, mw.base_id, mw._ok, mb._session_transcript = keep
(sd / "woke.json").unlink(missing_ok=True)


# I-5: 압축이 쉬기를 기다리는 동안 잠금을 쥐지 않는다
def lock_free():
    with open(sd / "slash.lock", "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(fh, fcntl.LOCK_UN)
        return True


seen_kw = []
mc.mds.run_slash = lambda tmux, cmd, channel, mid, **kw: seen_kw.append(kw) or True
got = send(event("i5", "compact", age=60))
check(got.get("state") == "ok" and 500 < seen_kw[0].get("timeout", 0) <= 540 and seen_kw[0].get("free_while_waiting"),
      f"I-5 넘긴 값: {got} {seen_kw}")

busy, sent_keys = [True], []


class Eng:
    CAPTURE_ARGS = ()

    def input_empty(self, name):
        return True

    def input_holds_text(self, screen, cmd):
        return False


class Out:
    stdout = ""


keep = (mb._room_busy, mc.mds.marina_engine.engine_of, ms._tmux, ms.tmux_leave_mode)
mb._room_busy = lambda rec: (True, busy[0])
mc.mds.marina_engine.engine_of = lambda rec: Eng()
ms._tmux = lambda *a, **k: sent_keys.append(a) or Out()
ms.tmux_leave_mode = lambda name: None
result = []
t = threading.Thread(target=lambda: result.append(real_run_slash(
    "t", "/compact", ch, "", poll=0.2, settle=0.0, timeout=20.0, free_while_waiting=True)))
t.start()
time.sleep(0.5)
check(any(lock_free() or time.sleep(0.05) for _ in range(10)), "I-5 기다리는 동안 잠금을 쥠")
busy[0] = False
for _ in range(100):
    if any("Enter" in a for a in sent_keys):
        break
    time.sleep(0.05)
busy[0] = True                                  # 압축이 도는 중
time.sleep(2.0)
check(t.is_alive() and lock_free(), f"I-5 친 뒤에도 잠금을 쥠: {result}")
busy[0] = False
t.join(20)
check(result == [True] and any("/compact" in a for a in sent_keys), f"I-5 압축 입력: {result} {sent_keys}")
mb._room_busy, mc.mds.marina_engine.engine_of, ms._tmux, ms.tmux_leave_mode = keep


# Minor: 압축 도중 방이 죽으면 '압축했어'가 아니다
def dies(*a, **kw):
    alive[0] = False
    return True


mc.mds.run_slash = dies
got = send(event("d1", "compact"))
check(got.get("state") == "failed" and "꺼" in got.get("message", ""), f"압축 중 방이 죽음: {got}")
alive[0] = True

# I-13: 띄우는 환경은 한 번에 하나씩
real_apply, path0 = marina_tmux.apply_launch_env, os.environ["PATH"]
marina_tmux.apply_launch_env = lambda s: os.environ.__setitem__("PATH", str(s)) or True
inside, release, order = threading.Event(), threading.Event(), []


def first_scope():
    with ms.launch_env_scope(Path("A")):
        inside.set()
        release.wait(5)
        order.append(("A", os.environ["PATH"]))


def second_scope():
    with ms.launch_env_scope(Path("B")):
        with ms.launch_env_scope(Path("C")):        # 겹쳐 불러도 안 멈춘다
            pass
        order.append(("B", os.environ["PATH"]))


t1, t2 = threading.Thread(target=first_scope, daemon=True), threading.Thread(target=second_scope, daemon=True)
t1.start()
inside.wait(5)
t2.start()
time.sleep(0.3)
release.set()
t1.join(5)
t2.join(5)
check(order == [("A", "A"), ("B", "B")] and os.environ["PATH"] == path0, f"I-13 환경이 섞임: {order} {os.environ['PATH'][:40]}")
marina_tmux.apply_launch_env, os.environ["PATH"] = real_apply, path0

# 데몬 경로의 깨우기는 사람의 환경을 입히는 길로
alive[0] = False
ms.launched_by = lambda: "daemon"
ms.start_with_launch_env = lambda ref, s, *a, **k: calls.append(("start-env", ref)) or ([ref], [])
calls.clear()
got = send(event("w1", "wake"))
check(got.get("state") == "ok" and calls == [("start-env", "proj/feat/a")], f"데몬 깨우기: {got} {calls}")
ms.launched_by = lambda: ""

# Minor: DB 쓰기·읽기가 실패해도 '하는 중'·'곧 할게'가 남지 않는다
real_get, real_put = mj.meta_get, mj.meta_set
br.RETRY_S = 0.01


def drop(states):
    def meta_set(key, value):
        if key.startswith(mc.KEY) and json.loads(value)["state"] in states:
            return
        real_put(key, value)
    return meta_set


mj.meta_set = drop(("running", "ok", "failed"))
got = send(event("db1", "model", "fable"))
check(got.get("state") == "failed" and room().get("model") != "fable", f"'하는 중'을 못 적음: {got}")
mj.meta_set = drop(("ok", "failed"))
got = send(event("db2", "model", "sonnet"))
check(got.get("state") == "ok" and room().get("model") == "sonnet", f"결과를 못 적음: {got}")
mj.meta_set = real_put
mc.apply_pending(b)
check(json.loads(real_get(mc.KEY + "db2")).get("state") == "ok", f"나중에 다시 적기: {real_get(mc.KEY + 'db2')}")
e = event("db3", "model", "opus")
mc.accept(e, "db3")
mj.meta_get = lambda key, default="": "" if key == mc.KEY + "db3" else real_get(key, default)
mc.run(b, e, "db3")
check((mc.stored("db3") or {}).get("state") == "failed", f"못 읽으면 '곧 할게'가 남음: {mc.stored('db3')}")
mj.meta_get = real_get

# Minor: 목록을 못 주는 도구가 있어도 options 가 매번 기다리지 않는다
real_reader = mc._READERS["gemini"]
mc._READERS["gemini"] = lambda: time.sleep(0.4) or {"models": [], "efforts": []}
mc._cache.pop("gemini", None)
mc.options()
time.sleep(0.5)
t0 = time.time()
mc.options()
check(time.time() - t0 < 0.3, f"options 가 또 기다림: {time.time() - t0:.2f}")
mc._READERS["gemini"] = real_reader

# S16: 켜진 방이 0개여도 모도리를 쓰는 설정이면 다리가 돈다
real_start = br.Bridge.start
br.Bridge.start = lambda self: self._spawn(self.stopping.wait, 5)
saved_cfg = cfg_path.read_text()
sock = Path(br.socket_path())
assert str(sock).startswith(str(home)), f"시험이 실 허브를 본다: {sock}"
cfg = json.loads(saved_cfg)
cfg.pop("modoriRooms")
cfg_path.write_text(json.dumps(cfg))
check(br.ensure(None) is None, "모도리 없는 맥에서 다리가 뜸")
for label, on in (("modoriRooms 키", lambda: cfg_path.write_text(json.dumps(dict(cfg, modoriRooms=[])))),
                  ("허브 소켓", lambda: (sock.parent.mkdir(parents=True, exist_ok=True), sock.write_text("")))):
    on()
    got_bridge = br.ensure(None)
    check(got_bridge is not None and br.ensure(got_bridge) is got_bridge and not got_bridge.stopping.is_set(), f"{label}: 다리가 안 뜸")
    if got_bridge:
        got_bridge.stopping.set()
    cfg_path.write_text(json.dumps(cfg))
sock.unlink(missing_ok=True)
cfg_path.write_text(saved_cfg)
br.Bridge.start = real_start
