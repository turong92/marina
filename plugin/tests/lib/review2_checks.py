"""합친 코드의 리뷰 지적(N-*·M-*) — tasknew_checks.py 가 끝에서 같은 이름공간으로 이어 실행한다."""
import argparse
import fcntl
import threading

import marina_tmux as mtx
import marina_room_new as mrnew
import marina_room_life as mrlife
import marina_discord_wake as mw
import marina_discord_slash as mds
import marina_discord_input as mdi
import marina_discord_ask as mda
import marina_discord_outbox as mdo
import marina_discord_renew as mrenew
import marina_hooks_turn as mht

nodiscord = json.dumps({"modoriRooms": []})


class Hub(br.Bridge):
    events: list = []

    def call(self, method, path, *a, **k):
        if method == "GET" and path.startswith("/relay/deliveries"):
            since = int(path.split("since=")[1].split("&")[0]) if "since=" in path else None
            got = [] if since is None else [e for e in Hub.events if e["seq"] > since]
            return 200, {"cursor": max([e["seq"] for e in Hub.events], default=100), "events": got}
        return 200, {}


def turn(hub):
    hub.safe(hub.in_step)
    hub.drain()
    mc.join()


# N-2: 켜진 방 0개의 첫 새 할 일 — 방이 실제로 생긴다. 봇이 다시 떠도 cursor 뒤의 명령을 받는다
mst.config_path().write_text(nodiscord, encoding="utf-8")
for f in home.glob("journal.sqlite*"):
    f.unlink()
first_bridge = Hub()
turn(first_bridge)
check(mj.meta_get(br.CURSOR, None) == "100", f"N-2 첫 cursor 를 안 적음: {mj.meta_get(br.CURSOR, None)!r}")
first_bridge.stopping.set()
ms.suggest_slug = lambda text: "zero-job"
Hub.events = [{"seq": 101, "id": "z1", "kind": "task.new", "op": "task.new", "clientId": "z1", "channelId": "rooms",
               "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(), "project": "proj", "folder": "new",
               "engine": "auto", "text": "첫 일", "attachments": [{"id": "a9", "filename": "p.txt", "path": str(home / "first.txt")}]}]
(home / "first.txt").write_text("첨부", encoding="utf-8")

# N-5: 만드는 동안은 환경 잠금을 안 쥐고 tmux 를 띄울 때만 쥔다
held = {}


def locked_elsewhere():
    out = []
    def probe():
        ok = mtx._LAUNCH_ENV_LOCK.acquire(blocking=False)
        if ok:
            mtx._LAUNCH_ENV_LOCK.release()
        out.append(not ok)
    t = threading.Thread(target=probe)
    t.start()
    t.join()
    return out[0]


real_wt, real_start = mrnew.mla.worktree_create, ms.tmux_start
mrnew.mla.worktree_create = lambda *a: held.setdefault("worktree", locked_elsewhere()) and None or real_wt(*a)
ms.tmux_start = lambda *a, **k: held.__setitem__("tmux", locked_elsewhere()) or real_start(*a, **k)
second = Hub()
turn(second)
second.stopping.set()
mrnew.mla.worktree_create, ms.tmux_start = real_wt, real_start
got = mc.stored("z1") or {}
zero = rec_of(got)
check(got.get("state") == "ok" and zero and ms.tmux_alive(zero.get("tmux", "")), f"N-2 켜진 방 0개의 새 할 일: {got}")
check(held == {"worktree": False, "tmux": True}, f"N-5 환경 잠금 범위: {held}")

# N-4: 앱에서 만든 지시는 허브에도 owner 글로(첨부 포함), 방 폴더로 보낸 것도
zch = str(zero.get("channelId") or "")


def outgoing():
    return [r for r in mj.pending("modori", rooms={zch}) if r["kind"] == "owner"]


rows = outgoing()
check([r["text"] for r in rows] == ["첫 일"] and rows[0]["files"], f"N-4 첫 지시가 허브로 안 감: {rows}")
real_put = mr._put
mr._put = lambda *a: "delivered"
got = send("z2", text="방에 보낸 일", folder=f"room-{zch}", attachments=[{"id": "a8", "filename": "q.txt", "path": str(home / "first.txt")}])
rows = [r for r in outgoing() if r["text"] == "방에 보낸 일"]
check(got.get("state") == "ok" and len(rows) == 1 and rows[0]["files"], f"N-4 방 폴더 글: {got} {rows}")
if rows:
    mj.link(rows[0]["id"], discord_id="424242")
    check(mj.echo_ids().get("424242"), "N-4 echo_ids 가 새 origin 을 못 봄")

# M-1: 원문 파일은 새 세션 설정이 켜진 방에서만
secret = "토큰은 sk-ant-api03-" + "A" * 40
zsd = Path(zero["stateDir"])
ref = "proj/zero-job"
mr.tell(ref, secret, long=True)
check(not list((zsd / "inbox").glob("tag-*.txt")), "M-1 꺼진 방에 원문 파일")
(home / "session-per-task.json").write_text(json.dumps({"rooms": [ref]}), encoding="utf-8")
mr.tell(ref, secret, long=True)
check(list((zsd / "inbox").glob("tag-*.txt")), "M-1 켜진 방에 원문 파일이 없음")
(home / "session-per-task.json").unlink()
mr._put = real_put

# N-3: 디코 설정이 없어도 다리에서 온 승인·답·멈추기는 통과, 디코 길의 검사는 그대로
(zsd / "perm-0123456789ab.json").write_text("{}", encoding="utf-8")
check(mds.perm(zch, "", "0123456789ab", True) == "누를 권한이 없어", "N-3 디코 길 승인이 느슨해짐")
check(mdi.interrupt(zch, "", "") == "멈출 권한이 없어", "N-3 디코 길 멈추기가 느슨해짐")
check(mda.answer(zch, "", 0, picks=[0]) == "답할 권한이 없어", "N-3 디코 길 답이 느슨해짐")
for name, fn in (("승인", lambda: mds.perm(zch, "", "0123456789ab", True, verified=True)),
                 ("멈추기", lambda: mdi.interrupt(zch, "", "", verified=True)),
                 ("답", lambda: mda.answer(zch, "", 0, picks=[0], verified=True))):
    try:
        out = fn()
    except Exception as exc:
        out = f"오류 {exc!r}"
    check("권한" not in out and "오류" not in out, f"N-3 {name}: {out}")
check((zsd / "perm-0123456789ab.answer").exists(), "N-3 승인이 안 적힘")
passed = []
real_int, br.mdi.interrupt = br.mdi.interrupt, lambda *a, **k: passed.append(k) or "멈췄어"
Hub()._handle({"seq": 5, "kind": "stop", "channelId": f"room-{zch}"}, "s1")
br.mdi.interrupt = real_int
check(passed == [{"verified": True}], f"N-3 다리가 확인된 형으로 안 넘김: {passed}")

# N-6: 채워 넣은 값은 저장하지 않는다
mst.config_path().write_text(json.dumps({"modoriRooms": []}), encoding="utf-8")
mst.save_config(mst.load_config())
check("guildId" not in config() and "tokenFile" not in config() and not raises(mst.load_config), f"N-6 저장: {config()}")

# M-2
real_open = mj._open


def bad_open(*a, **k):
    raise OSError("db")


mj._open = bad_open
try:
    check(mj.parts(1) == [], "M-2 parts")
except OSError:
    check(False, "M-2 parts 가 예외를 올림")
mj._open = real_open

# M-3: stop 은 새 할 일 스레드를 기다린다
slow = threading.Thread(target=time.sleep, args=(0.5,), daemon=True)
slow.start()
mc._threads.append(slow)
Hub().stop()
check(not slow.is_alive(), "M-3 stop 이 안 기다림")

# M-4: 방 켜기가 실패하면 기록을 남기지 않는다
real_set = mst.set_modori_room


def no_set(r, on):
    if on:
        raise ms.SessionError("설정 못 씀")
    real_set(r, on)


mst.set_modori_room = no_set
check(raises(lambda: ms.cmd_new("proj", "half-job", start=False, discord="off")), "M-4 실패해야")
mst.set_modori_room = real_set
check(not [x for x in ms.load_sessions() if x.get("task") == "half-job"], "M-4 죽은 방 기록이 남음")

# M-5: 여러 스레드가 적어도 방 기록이 안 빠진다
real_load = ms.load_sessions


def slow_load():
    items = real_load()
    time.sleep(0.05)
    return items


ms.load_sessions = slow_load
threads = [threading.Thread(target=mrnew._register, args=({"project": "proj", "task": f"par{i}", "channelId": str(i)}, False))
           for i in range(5)]
for t in threads:
    t.start()
for t in threads:
    t.join()
ms.load_sessions = real_load
check(len([x for x in ms.load_sessions() if str(x.get("task")).startswith("par")]) == 5, "M-5 방 기록이 빠짐")
for i in range(5):
    mrnew._unregister({"project": "proj", "task": f"par{i}"})

# M-6: 채널 없는 방은 디코를 안 읽고 끊긴 일을 이어받는다
keep = (mw.wake, mw.interrupted, mw._resume_interrupted, ms.tmux_alive)
mw.wake = lambda c, **k: "failed:gone"
mw.interrupted, mw._resume_interrupted, ms.tmux_alive = lambda r, n: True, lambda r, n, *a: True, lambda n: False
check(mw.wake_after_idle(zch) == "woke", "M-6 채널 없는 방 이어받기")
mw.wake, mw.interrupted, mw._resume_interrupted, ms.tmux_alive = keep

# 남은 걱정: 새 세션으로 갈아탄 뒤 늦게 올라간 글은 지난 기록에서도 찾는다
past = home / "past.jsonl"
past.write_text(json.dumps({"message_id": "7777"}) + "\n", encoding="utf-8")
keep = (mj.echo_ids, ms.find_transcript, mb._session_transcript)
mj.echo_ids, ms.find_transcript, mb._session_transcript = lambda: {"55": "7777"}, lambda sid: past if sid == "old" else None, lambda r: None
check(mw._put_in_room(dict(zero, pastSessions=[{"sessionId": "old"}]), [{"id": "55"}]) == {"55"}, "지난 기록을 안 봄")
mj.echo_ids, ms.find_transcript, mb._session_transcript = keep

# M-9: 이미 첨부로 올라간 파일이 나중에 지워져도 '못 올렸어'를 안 붙인다
line = {"files": ["/nonexistent/a.png", "/nonexistent/b.png"], "text": "t", "data": {"attached": ["/nonexistent/a.png"]}}
check(mdo._full_text(line).endswith("b.png") and "a.png" not in mdo._full_text(line), f"M-9: {mdo._full_text(line)}")

# M-8: 방을 지우면 modoriRooms 에서도 빠진다
mst.set_modori_room(ref, True)
mrlife.teardown(dict(zero))
check(ref not in config().get("modoriRooms", []), "M-8 지운 방이 켜진 채")

# M-10: 반쪽 설정 + --no-discord
mst.config_path().write_text(json.dumps({"guildId": "G1"}), encoding="utf-8")
r = subprocess.run(["bash", os.environ["MARINA_SESSION_BIN"], "new", "proj", "half-cli", "--no-start", "--no-discord"],
                   capture_output=True, text=True, timeout=120, cwd=str(home))
check(r.returncode == 0, f"M-10: {r.returncode} {r.stderr[-300:]}")

# M-11
mst.config_path().write_text(original, encoding="utf-8")
(home / "dash.txt").write_text("-p 로 해 줘", encoding="utf-8")
seen = []
keep = (ms.cmd_new, mrnew.mth.is_chat_project)
ms.cmd_new = lambda *a, **k: seen.append(k) or {"project": "proj", "task": "x", "url": "", "tmux": "", "warning": "", "root": ""}


def cli(**kw):
    base = dict(project="proj", task="x", base="", no_start=True, from_id="", title="", codex=False, gemini=False,
                no_discord=True, model="", effort="", first_file="")
    return mrnew.cli_new(argparse.Namespace(**dict(base, **kw)))


cli(first_file=str(home / "dash.txt"))
check(seen and not seen[-1]["first"].startswith("-") and "-p 로" in seen[-1]["first"], f"M-11 '-': {seen}")
for kw in ({"model": "opus"}, {"first_file": str(home / "dash.txt")}):
    check(raises(lambda: cli(from_id="abc", **kw)), f"M-11 --from 에서 말없이 무시: {kw}")
ms.cmd_new, mrnew.mth.is_chat_project = keep
