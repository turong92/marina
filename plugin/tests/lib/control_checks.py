"""모도리 방 조작(marina_modori_control) — test-session-say.sh 가 bridge_checks.py 뒤에 부른다(시험 파일 수 상한).
약속: docs/handoff/2026-12-23-modori-move-contract.md '방 조작 약속'."""
import datetime
import json
import os
import sys
import tempfile
from pathlib import Path

import marina_session as ms
import marina_codex
import marina_engine_claude as claude
import marina_journal as mj
import marina_discord_restart as mdr
import marina_modori_bridge as br
import marina_modori_control as mc
import marina_code_server as code

home = Path(os.environ["MARINA_HOME"])
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def room():
    return ms.find_session("proj/feat/a")


def put_room(**fields):
    items = ms.load_sessions()
    for x in items:
        if x.get("project") == "proj" and x.get("task") == "feat/a":
            for k, v in fields.items():
                x.pop(k, None) if v is None else x.__setitem__(k, v)
    ms.save_sessions(items)


# ── 고를 목록의 원천: 도구 흉내(--help·models)
stub = Path(tempfile.mkdtemp(prefix="stub"))
(stub / "claude").write_text(
    "#!/bin/sh\ncat <<'X'\n  --effort <level>    Effort level for the current session (low, medium,\n"
    "                      high, max)\n  --model <model>     Model for the current session. Use an alias for the\n"
    "                      latest model (e.g. 'fable', 'opus', or 'sonnet') or a\n                      model's full name.\nX\n")
(stub / "agy").write_text("#!/bin/sh\necho 'Fetching available models...'\nprintf 'gemini-x\\tGemini X\\n'\n")
for f in stub.iterdir():
    f.chmod(0o755)
os.environ["PATH"] = f"{stub}{os.pathsep}{os.environ['PATH']}"
codex_dir = marina_codex.codex_home(marina_codex.DEFAULT_ACCOUNT)
assert str(codex_dir).startswith(str(home.parent)) or "tmp" in str(codex_dir), f"시험이 실 코덱스 홈을 본다: {codex_dir}"
codex_dir.mkdir(parents=True, exist_ok=True)
(codex_dir / "models_cache.json").write_text(json.dumps({"models": [
    {"slug": "gpt-a", "display_name": "GPT A", "visibility": "list",
     "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}, {"effort": "ultra"}]},
    {"slug": "gpt-b", "display_name": "GPT B", "visibility": "list",
     "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]},
    {"slug": "gpt-hidden", "visibility": "hide", "supported_reasoning_levels": []}]}))

# ── 띄우는 인자: 값이 없으면 아무것도 안 붙인다
put_room(model=None, effort=None)
argv = claude.claude_argv("proj", "feat/a", first="첫")
check("--model" not in argv and "--effort" not in argv, f"값 없는데 인자: {argv}")
put_room(model="opus", effort="high")
argv = claude.claude_argv("proj", "feat/a", first="첫")
check(argv[-1] == "첫" and argv[argv.index("--model") + 1] == "opus" and argv[argv.index("--effort") + 1] == "high",
      f"클로드 인자: {argv}")
chat = ms.find_session("chat/shopping")
items = ms.load_sessions()
next(x for x in items if x.get("stateDir") == chat["stateDir"])["model"] = "sonnet"
ms.save_sessions(items)
argv = claude.chat_argv("chat", "shopping", "sid", first="첫")
check(argv[-2:] == ["--", "첫"] and argv[argv.index("--model") + 1] == "sonnet", f"채팅 인자: {argv}")
# 한 지시만 코덱스로 도는 클로드 방 — 클로드 값이 코덱스로 새지 않는다
argv = marina_codex.codex_argv(dict(room(), engine="codex"), first="첫")
check("-m" not in argv and not any("reasoning_effort" in a for a in argv), f"클로드 값이 코덱스로: {argv}")
argv = marina_codex.codex_argv(dict(room(), kind="codex", model="gpt-a", effort="low"), first="첫")
check(argv[argv.index("-m") + 1] == "gpt-a" and "model_reasoning_effort=low" in argv and argv[-1] == "첫", f"코덱스 인자: {argv}")
put_room(model=None, effort=None)

# ── 다리: 조작 받기
global_settings = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"
before = global_settings.read_bytes() if global_settings.exists() else None
cfg_path = home / "discord.json"
cfg = json.loads(cfg_path.read_text())
cfg["modoriRooms"] = ["proj/feat/a"]
cfg_path.write_text(json.dumps(cfg))
ch = str(room()["channelId"])
(home / "accounts").mkdir(exist_ok=True)
(home / "accounts" / "b.token").write_text("x\n")

real_force, real_run_slash = mdr.force_restart, mc.mds.run_slash
alive, blockers, calls = [False], [], []
ms.tmux_alive = lambda name: alive[0]
mdr.restart_blockers = lambda rec: list(blockers)
mdr.force_restart = lambda refs, log=None, **kw: calls.append(("restart", list(refs))) or (list(refs), [])
mc.mds.run_slash = lambda tmux, cmd, channel, mid, **kw: calls.append(("slash", cmd, mid)) or True
mc.mrl.cli_stop = lambda a: calls.append(("stop", a.ref))
ms.cmd_start = lambda ref, **kw: calls.append(("start", ref)) or ([ref], [])
ms.launched_by = lambda: ""


class Bridge(br.Bridge):
    """허브 없이."""

    def call(self, method, path, *a, **kw):
        return 200, {"id": "h"}


b = Bridge()
b.fetched = 0
seq = [0]


def event(cid, op, value=None, age=0.0, kind="control", channel=None):
    seq[0] += 1
    stamp = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=age)
    e = {"seq": seq[0], "kind": kind, "id": cid, "clientId": cid, "op": op, "channelId": channel or f"room-{ch}",
         "timestamp": stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")}
    if value is not None:
        e["value"] = value
    return e


def send(e):
    b._take(e)
    b.drain()
    mc.join()
    return mc.stored(e["id"]) or {}


got = send(event("c1", "model", "opus"))
check(got.get("state") == "ok" and room().get("model") == "opus" and got.get("room") == f"room-{ch}", f"model: {got}")
got = send(event("c2", "effort", "high"))
check(got.get("state") == "ok" and room().get("effort") == "high", f"effort: {got}")
got = send(event("c3", "model", "nope"))
check(got.get("state") == "failed" and room().get("model") == "opus", f"없는 모델: {got}")
got = send(event("c4", "model", "sonnet", age=700))
check(got.get("state") == "failed" and "늦게" in got.get("message", "") and room().get("model") == "opus", f"늦은 명령: {got}")
send(event("c1", "model", "sonnet"))
check(room().get("model") == "opus", "끝난 명령을 다시 함")
mj.meta_set(mc.KEY + "c5", json.dumps({"state": "running", "message": "", "room": f"room-{ch}"}))
got = send(event("c5", "compact"))
check(got.get("state") == "unknown" and not [c for c in calls if c[0] == "slash"], f"돌다 죽은 명령: {got} {calls}")
got = send(event("c6", "task.new", kind="task.new", channel="rooms"))
check(got.get("state") == "failed" and "프로젝트" in got.get("message", ""), f"task.new: {got}")
got = send(event("c7", "model", "opus", channel="room-999999"))
check(got.get("state") == "failed", f"꺼진 방: {got}")
got = send(event("c8", "account", "zz"))
check(got.get("state") == "failed", f"없는 계정: {got}")
got = send(event("c9", "account", "b"))
check(got.get("state") == "ok" and ms.account_of(Path(room()["stateDir"])) == "b", f"account: {got}")

got = send(event("s1", "compact"))
check(got.get("state") == "failed", f"자는 방 압축: {got}")
got = send(event("s2", "wake"))
check(got.get("state") == "ok" and ("start", "proj/feat/a") in calls, f"wake: {got} {calls}")
alive[0] = True
got = send(event("s3", "compact"))
check(got.get("state") == "ok" and ("slash", "/compact", "") in calls, f"compact: {got} {calls}")
blockers.append("작업 중")
got = send(event("s4", "sleep"))
check(got.get("state") == "failed" and "작업 중" in got.get("message", "") and not [c for c in calls if c[0] == "stop"],
      f"일하는 중 재우기: {got}")
# 켜진 방의 model — 일하는 중이면 미뤘다가 쉴 때 한 번 다시 띄운다
got = send(event("s5", "model", "sonnet"))
check(got.get("state") == "ok" and room().get("model") == "sonnet", f"일하는 중 model: {got}")
mc.apply_pending(b)
check(not [c for c in calls if c[0] == "restart"], f"일하는 중 다시 띄움: {calls}")
blockers.clear()
mc.apply_pending(b)
mc.apply_pending(b)
check([c for c in calls if c[0] == "restart"] == [("restart", ["proj/feat/a"])], f"쉬면 한 번: {calls}")
got = send(event("s6", "sleep"))
check(got.get("state") == "ok" and ("stop", "proj/feat/a") in calls, f"sleep: {got} {calls}")
after = global_settings.read_bytes() if global_settings.exists() else None
check(before == after, "전역 settings.json 이 바뀜")


# ── code.sock: /code/control·/code/options
def get(path):
    return code.answer(path)


status, body = get("/code/control?id=c1")
check(status == 200 and body["state"] == "ok" and body["room"] == f"room-{ch}" and body["message"], f"상태: {status} {body}")
status, body = get("/code/control?id=not-read-yet")
check(status == 200 and body["state"] == "queued", f"모르는 id: {body}")
check(get("/code/control")[0] == 400, "id 없이")

mc.options()                       # 목록은 뒤에서 채운다
mc.warm()
status, body = get("/code/options")
eng = {e["id"]: e for e in body.get("engines", [])}
check([m["id"] for m in eng["claude"]["models"]] == ["fable", "opus", "sonnet"], f"claude 모델: {eng['claude']}")
check([m["id"] for m in eng["claude"]["efforts"]] == ["low", "medium", "high", "max"], f"claude 에포트: {eng['claude']}")
check([m["id"] for m in eng["codex"]["models"]] == ["gpt-a", "gpt-b"], f"codex 모델: {eng['codex']}")
check([m["id"] for m in eng["codex"]["efforts"]] == ["low", "high"], f"codex 에포트: {eng['codex']}")
check(eng["gemini"]["models"] == [{"id": "gemini-x", "title": "Gemini X"}] and eng["gemini"]["efforts"] == [], f"gemini: {eng['gemini']}")
check([a["id"] for a in body["accounts"]] == ["a", "b"], f"계정: {body['accounts']}")
rows = body["rooms"]
check(len(rows) == 1 and rows[0]["ref"] == "proj/feat/a" and rows[0]["id"] == f"room-{ch}", f"방: {rows}")
r = rows[0]
check((r["engine"], r["model"], r["effort"], r["account"], r["alive"]) == ("claude", "sonnet", "high", "b", True), f"방 값: {r}")
check(r["ops"] == ["model", "effort", "account", "compact", "sleep"], f"ops: {r['ops']}")
alive[0] = False
check(get("/code/options")[1]["rooms"][0]["ops"] == ["model", "effort", "account", "wake"], "자는 방 ops")

exec((Path(__file__).parent / "control_review_checks.py").read_text(encoding="utf-8"))

if fails:
    print("\n".join(fails))
    sys.exit(1)
print("control_checks ok")
