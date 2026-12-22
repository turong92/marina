"""디코 전송 리뷰 지적(모도리 이사 S21) — test-session-say.sh 가 부른다(시험 파일 수 상한)."""
import inspect
import json
import os
import socket
import sqlite3
import stat
import sys
import threading
import time
from pathlib import Path

import marina_session as ms
import marina_share
import marina_discord_ask as ask
import marina_discord_outbox as mo
import marina_discord_panes as mdp
import marina_discord_renew as mrn
import marina_discord_slash as mds
import marina_forum as mfo
import marina_hooks_activity as mha
import marina_hooks_stop as mhs
import marina_modori_bridge as br
import marina_modori_reply as mr
import marina_room_store as mst
import marina_journal as mj

home = Path(os.environ["MARINA_HOME"])
fd = Path(sys.argv[1])
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def sql(q, *a):
    c = sqlite3.connect(str(home / "journal.sqlite"))
    try:
        out = c.execute(q, a).fetchall()
        c.commit()
    finally:
        c.close()
    return out


def due():
    sql("UPDATE outbox SET next_at=0")


def drain():
    due()
    mo.drain()


def posted(cid):
    f = fd / "posted.json"
    return json.loads(f.read_text()).get(str(cid), []) if f.exists() else []


def count(needle, cid):
    return sum(needle in str(m.get("content")) for m in posted(cid))


def log():
    return [json.loads(x) for x in (fd / "log.jsonl").read_text().splitlines()]


def done(line):
    r = sql("SELECT done_rev, error FROM outbox WHERE outlet='discord' AND line=?", line)
    return (r[0][0] > 0, str(r[0][1] or "")) if r else (False, "")


def section(name, fn):
    try:
        fn()
    except Exception as exc:
        import traceback
        check(False, f"{name}: {type(exc).__name__}: {exc}\n{traceback.format_exc()[-600:]}")


rec = ms.find_session("proj/feat/a")
sd, ch = Path(rec["stateDir"]), str(rec["channelId"])
os.environ["DISCORD_STATE_DIR"] = str(sd)
for f in list(sd.glob("perm-*")) + [sd / "question.json", sd / "question-done-at", sd / "interrupted", sd / "threads.json",
                                    sd / "renewing"]:
    f.unlink(missing_ok=True)
for suffix in ("", "-wal", "-shm"):
    (home / f"journal.sqlite{suffix}").unlink(missing_ok=True)
cfg_path = home / "discord.json"
cfg = json.loads(cfg_path.read_text())
cfg_path.write_text(json.dumps(dict(cfg, modoriRooms=["proj/feat/a"])))
(fd / "unique_ids").write_text("1")
(fd / "posted.json").unlink(missing_ok=True)
up = os.environ["MARINA_DISCORD_API"]
s = socket.socket()
s.bind(("127.0.0.1", 0))
down = f"http://127.0.0.1:{s.getsockname()[1]}"
s.close()
big = sd.parent / "s21-attach.txt"
big.write_text("첨부")
real_req, real_upload = ms.Discord._req, marina_share.upload_message


def flaky(prefix):
    """content 가 prefix 로 시작하는 POST 만 연결 실패처럼."""
    def req(self, method, path, body=None):
        if method == "POST" and str((body or {}).get("content") or "").startswith(prefix):
            try:
                raise TimeoutError("timed out")
            except OSError:
                raise ms.SessionError("Discord 응답을 받지 못했어: timed out")
        return real_req(self, method, path, body)
    return req


# ── I-1: 첨부 답은 한 번만 — 업로드에도 nonce, 올라간 조각은 적어 두고 이어서
def i1():
    check(mj.OUT_HOLD_S > inspect.signature(real_upload).parameters["timeout"].default, f"잡는 시간 {mj.OUT_HOLD_S}")
    (fd / "no_nonce").write_text("1")        # nonce 없이도 다시 안 올려야 한다
    try:
        for label, direct in (("직접", True), ("통", False)):
            a, b = f"{label}A".ljust(2000, "a"), f"{label}B 꼬리"
            ms.Discord._req = flaky(f"{label}B")
            if direct:
                out = ms.chat_tool("reply", {"chat_id": ch, "text": a + b, "files": [str(big)]})
                check(not out.startswith("sent"), f"I-1 둘째 조각 실패: {out}")
            else:
                line = mj.record(ch, "reply", key="r:i1", text=a + b, files=[str(big)])
                mj.queue(line)
                mo.drain()
            ms.Discord._req = real_req
            drain()
            drain()
            heads = count(f"{label}Aa", ch)
            ups = sum(1 for e in log() if f"{label}Aa" in str(((e.get("b") or {}).get("payload") or {}).get("content")))
            check(heads == 1 and ups == 1 and count(b, ch) == 1, f"I-1 {label}: 첫 조각 {heads}/{ups} 꼬리 {count(b, ch)}")
    finally:
        ms.Discord._req = real_req
        (fd / "no_nonce").unlink()
    pay = [(e.get("b") or {}).get("payload") for e in log() if (e.get("b") or {}).get("payload")]
    check(pay and all(p.get("nonce") and p.get("enforce_nonce") for p in pay[-2:]), f"I-1 업로드 nonce: {pay[-1:]}")


# ── I-2: 디코 전체 장애는 버리지 않고, 그 줄만의 실패는 몇 번 뒤 넘긴다
def i2():
    bad = mj.record(ch, "reply", key="r:i2", text="독 든 답")
    nxt = mj.record(ch, "reply", key="r:i2b", text="뒤의 답")
    mj.queue(bad)
    mj.queue(nxt)
    os.environ["MARINA_DISCORD_API"] = down
    for _ in range(20):
        drain()
    os.environ["MARINA_DISCORD_API"] = up
    check(not done(bad)[0], f"I-2 장애 중 버림: {done(bad)}")

    def req(self, method, path, body=None):
        if str((body or {}).get("content") or "").startswith("독"):
            raise ValueError("이 줄만 깨짐")
        return real_req(self, method, path, body)
    ms.Discord._req = req
    try:
        for _ in range(mo.MAX_FAILS + 1):
            drain()
    finally:
        ms.Discord._req = real_req
    check(done(bad)[0] and "이 줄만 깨짐" in done(bad)[1], f"I-2 안 넘김: {done(bad)}")
    check(count("뒤의 답", ch) == 1, "I-2 뒷줄이 막힘")

    class Dc:
        def _req(self, method, path, body=None):
            raise mst.DiscordError(500, "죽음")
    live = sd / mfo.PROGRESS_LIVE
    live.write_text(json.dumps({"55": {"tid": "9", "msg": "1", "lines": ["a"], "t0": time.time()}}))
    try:
        mfo._progress_line(Dc(), sd, "proj", "9", "55", "b", True)
        check(False, "I-2 strict 진행 실패가 조용함")
    except mst.DiscordError as exc:
        check(exc.code == 500, f"I-2 strict 원래 오류: {exc.code}")
    except mst.SessionError as exc:
        check(False, f"I-2 strict 가 원래 오류를 뭉갬: {exc}")
    live.unlink()
    dc = mj.quick(ms.Discord("test-token", base=down), ch)          # 한 번 못 닿은 객체의 다음 호출도 '장애'다
    for _ in range(2):
        try:
            dc.me()
        except ms.SessionError as exc:
            check(mo._outage(exc), f"I-2 장애를 줄 탓으로: {exc}")


# ── I-3: 디코 4xx 여도 기록에 남았으면 도구는 성공
def i3():
    (fd / "fail_post").write_text("403")
    try:
        out = ms.chat_tool("reply", {"chat_id": ch, "text": "거절될 답"})
    except ms.SessionError as exc:
        out = f"ERR {exc}"
    finally:
        (fd / "fail_post").unlink()
    check("기록에는 남겼고" in out and "403" in out, f"I-3: {out}")
    drain()
    check(count("거절될 답", ch) == 0, "I-3 포기한 답을 통이 올림")


# ── I-6: 디코가 끊겼던 권한 카드는 닫을 때 버튼이 없어진다
def patched(mid):
    return [e for e in log() if e.get("m") == "PATCH" and e["p"].endswith(f"/messages/{mid}")
            and (e.get("b") or {}).get("components") == []]


def card(needle):
    return next((m for m in posted(ch) if needle in json.dumps(m, ensure_ascii=False) and m.get("components")), {})


def i6():
    req = {"tool_name": "Bash", "session_id": "s6", "transcript_path": "/nonexistent",
           "tool_input": {"command": "ls", "description": "늦은 권한"}}
    os.environ["MARINA_DISCORD_API"] = down
    th = threading.Thread(target=ms.hook_permission, args=(req,), kwargs={"wait": 20, "poll": 0.05})
    import signal
    real_signal, signal.signal = signal.signal, lambda *a: None
    try:
        th.start()
        for _ in range(200):
            if list(sd.glob("perm-*.json")) and sql("SELECT 1 FROM outbox"):
                break
            time.sleep(0.05)
        time.sleep(0.3)
        os.environ["MARINA_DISCORD_API"] = up
        drain()
        mid = card("늦은 권한").get("id")
        token = next(sd.glob("perm-*.json")).stem[5:]
        (sd / f"perm-{token}.answer").write_text("allow")
        th.join(10)
    finally:
        signal.signal = real_signal
    check(bool(mid) and bool(patched(mid)), f"I-6 훅: 버튼이 남음 {mid}")
    for n, close in (("panes", lambda f: mdp._pane_perm_close(f, json.loads(f.read_text()), ch, "⛔ 거부함")),
                     ("slash", lambda f: mds.clear_perms(sd, ch))):
        token = f"tok{n}"
        line = mj.perm_open(ch, token, f"권한 {n}")
        mj.sent(line, f"9{len(n)}00{ord(n[0])}")
        f = sd / f"perm-{token}.json"
        f.write_text(json.dumps({"token": token, "msg": "L0123456789abcdef"}))
        close(f)
        real = mj.find(key=f"perm:{token}")["discord_id"]
        check(bool(patched(real)), f"I-6 {n}: 실제 id 로 안 닫음")


# ── I-7: 질문 둘 중 하나만 먼저 답해도 카드가 뜬다
def i7():
    qs = [{"question": f"질문{n}?", "options": [{"label": "A"}, {"label": "B"}]} for n in (1, 2)]
    os.environ["MARINA_DISCORD_API"] = down
    check(ask.post_question(str(sd), ch, {"questions": qs}, started=time.time(), hook_pid=os.getpid()), "I-7 질문")
    st = json.loads((sd / "question.json").read_text())
    st["answers"][0] = [1]
    (sd / "question.json").write_text(json.dumps(st))
    mj.update(f"q:{st['msg']}:1", data={"answer": "A", "closed": True})
    os.environ["MARINA_DISCORD_API"] = up
    drain()
    check(bool(card(f"mq:{ch}:1:")), f"I-7 카드가 안 뜸: {posted(ch)[-1:]}")
    (sd / "question.json").unlink()


# ── Minor: 늦게 성공한 질문 카드를 알아본다
def qmark():
    qs = [{"question": "한번만?", "options": [{"label": "A"}, {"label": "B"}]}]
    os.environ["MARINA_DISCORD_API"] = down
    ask.post_question(str(sd), ch, {"questions": qs}, started=time.time(), hook_pid=os.getpid())
    os.environ["MARINA_DISCORD_API"] = up
    keep, mo.NONCE_S = mo.NONCE_S, 0.0       # nonce 창이 지난 것처럼
    (fd / "no_nonce").write_text("1")
    (fd / "lose_reply").write_text("1")
    try:
        drain()
        (fd / "lose_reply").unlink()
        drain()
    finally:
        (fd / "lose_reply").unlink(missing_ok=True)
        (fd / "no_nonce").unlink()
        mo.NONCE_S = keep
    n = sum("한번만?" in json.dumps(m, ensure_ascii=False) for m in posted(ch))
    check(n == 1, f"질문 카드 {n}번")
    (sd / "question.json").unlink(missing_ok=True)


# ── I-8: 카드는 마리나 봇, 답은 방의 봇
def i8():
    env = sd / ".env"
    keep = env.read_text() if env.exists() else None
    real_env = env.resolve() if env.exists() else env
    env.unlink(missing_ok=True)
    env.write_text("DISCORD_BOT_TOKEN=room-token\n")
    (fd / "extra_tokens").write_text("room-token")
    try:
        mj.queue(mj.record(ch, "reply", key="r:i8", text="방 봇의 답"))
        mj.queue(mj.record(ch, "reply", key="r:i8f", text="방 봇의 첨부", files=[str(big)]))
        mj.queue(mj.perm_open(ch, "i8", "마리나 봇의 카드"))
        drain()
    finally:
        env.unlink()
        if keep is not None:
            if real_env != env:
                env.symlink_to(real_env)
            else:
                env.write_text(keep)
        (fd / "extra_tokens").unlink()

    def auth(needle):
        return next((e.get("a") for e in log() if needle in json.dumps(e.get("b"), ensure_ascii=False)), None)
    got = (auth("방 봇의 답"), auth("방 봇의 첨부"), auth("마리나 봇의 카드"))
    check(got == ("Bot room-token", "Bot room-token", "Bot test-token"), f"I-8 토큰: {got}")


# ── I-9: 앱에서 보낸 지시에 단 답은 앱에서도 인용
def i9():
    mid = mj.new_mid()
    line = mj.record(ch, "owner", key="m:i9", text="앱 지시", origin="modori", modori_id="M-9")
    mj.bind_mid(mid, line)
    ans = mj.record(ch, "reply", key="r:i9", text="앱 답", reply_to=mid)
    b, got = br.Bridge(), []
    b.call = lambda method, path, body=None, *a, **k: got.append(body) or (200, {"id": "M-10"})
    b._send(ch, next(r for r in mj.pending("modori", limit=500) if r["id"] == ans))
    check(bool(got) and got[-1].get("replyTo") == "M-9", f"I-9 인용: {got}")


# ── I-11: 턴 끝 훅의 디코 객체는 짧은 제한
def i11():
    got = []
    real = (mhs._turn_end_archive, ms._session_from_env)
    mhs._turn_end_archive = lambda s, d, dc: got.append(dc.quick)
    try:
        ms.hook_stop({"transcript_path": "/nonexistent"})
    finally:
        mhs._turn_end_archive = real[0]
    check(got and got[0] > 0, f"I-11: {got}")


# ── I-12: 넣는 동안 통은 기다리고, 실패 표시가 남는다
def i12():
    seen = []

    def put(*a):
        mo.drain()
        seen.append(count("막힌 지시", ch))
        raise RuntimeError("창 없음")
    real, mr._put = mr._put, put
    os.environ.pop("DISCORD_STATE_DIR")
    try:
        mr.tell("proj/feat/a", "막힌 지시")
    except ms.SessionError:
        pass
    finally:
        mr._put = real
        os.environ["DISCORD_STATE_DIR"] = str(sd)
    drain()
    rows = [str(m.get("content")) for m in posted(ch) if "막힌 지시" in str(m.get("content"))]
    check(seen == [0] and len(rows) == 1 and "전달 못 함" in rows[0], f"I-12: {seen} {rows}")


# ── Minor: 앱에서 온 지시에도 받음·정지 반응(가짜 id → 실제 id)
def react():
    calls = []

    class Dc:
        def add_reaction(self, c, m, e):
            calls.append(("+", m))

        def remove_reaction(self, c, m, e):
            calls.append(("-", m))
    mid = mj.new_mid()
    line = mj.record(ch, "owner", key="t:react", text="반응", origin="modori")
    mj.bind_mid(mid, line)
    st = {}
    mha._mark(Dc(), ch, st, mid, "👀")
    check(calls == [] and not st.get("marked", {}).get(mid), f"디코 글이 없으면 넘김: {calls} {st}")
    mj.sent(line, "777")
    mha._mark(Dc(), ch, st, mid, "👀")
    mha._unmark(Dc(), ch, st, mid, "👀")
    check(calls == [("+", "777"), ("-", "777")], f"실제 id: {calls}")


# ── Minor: 새 세션으로 옮길 때 형이 보낸 키가 그대로
def secret():
    key = "ghp_" + "A1b2" * 8
    tags, got = [], []
    real_put, real_locked = mr._put, mrn._renew_locked
    mr._put = lambda r, n, text: tags.append(text) or "delivered"
    os.environ.pop("DISCORD_STATE_DIR")
    switch = home / "session-per-task.json"        # 원문 파일은 새 세션 설정이 켜진 방만
    switch.write_text('{"rooms": ["proj/feat/a"]}', encoding="utf-8")
    try:
        mr.tell("proj/feat/a", f"이 키 써 {key}")
        mid = tags[-1].split('message_id="', 1)[1].split('"', 1)[0]
        files = list((sd / "inbox").glob(f"tag-{mid}*"))
        check(len(files) == 1 and stat.S_IMODE(files[0].stat().st_mode) == 0o600, f"원문 파일 600: {files}")
        dump = b"".join(p.read_bytes() for p in home.glob("journal.sqlite*"))
        check(key.encode() not in dump, "원문이 기록 DB 에 평문")
        mrn._renew_locked = lambda *a, **k: got.append(a[7]) or "renewed"
        mrn.cmd_renew("proj/feat/a", mid)
        check(bool(got) and key in got[0], f"새 세션 본문에 키: {got}")
        check(not list((sd / "inbox").glob("tag-*")), "넣은 뒤 안 지움")
        mr.tell("proj/feat/a", f"같은 세션 {key}")          # 같은 세션이 받으면 훅이 지운다
        real_decide, mrn._decide = mrn._decide, lambda *a, **k: "같은 세션"
        try:
            mrn.hook_gate(rec, tags[-1])
        finally:
            mrn._decide = real_decide
        check(not list((sd / "inbox").glob("tag-*")), "같은 세션인데 파일이 남음")
    finally:
        switch.unlink()
        mr._put, mrn._renew_locked = real_put, real_locked
        os.environ["DISCORD_STATE_DIR"] = str(sd)


# ── Minor: 사라진 첨부는 이름을 적어 알린다
def gone():
    mj.queue(mj.record(ch, "reply", key="r:gone", text="첨부 보냄", files=[str(sd.parent / "없어진.png")]))
    drain()
    m = next((m for m in posted(ch) if "첨부 보냄" in str(m.get("content"))), {})
    check("없어진.png" in str(m.get("content")), f"사라진 첨부: {m.get('content')}")


for fn in (i1, i2, i3, i6, i7, qmark, i8, i9, i11, i12, react, secret, gone):
    section(fn.__name__, fn)
    ms.Discord._req = real_req
    os.environ["MARINA_DISCORD_API"] = up
    os.environ["DISCORD_STATE_DIR"] = str(sd)

big.unlink(missing_ok=True)
(fd / "unique_ids").unlink()
cfg.pop("modoriRooms", None)
cfg_path.write_text(json.dumps(cfg))
if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
