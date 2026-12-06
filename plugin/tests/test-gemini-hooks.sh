#!/usr/bin/env bash
# 전역 agy 플러그인 marina(MCP·훅) — 훅 입력은 agy 1.5.22 내장 문서의 camelCase JSON(conversationId·transcriptPath·lastUserInput·toolCall).
# 가장 중요한 것: 방 밖 agy 실행(DISCORD_STATE_DIR 없음)에서 MCP·훅이 아무것도 안 한다(Review Focus 3).
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../scripts" && pwd -P)"
PLUGIN="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../plugin-gemini" && pwd -P)"
export PLUGIN SCRIPTS
unset DISCORD_STATE_DIR MARINA_ROOM_KIND
PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - "$MARINA_HOME" <<'PY'
import io, json, os, subprocess, sys
from pathlib import Path
import marina_session as ms
import marina_gemini as mg
import marina_gemini_hook as gh

home = Path(sys.argv[1])
PLUGIN = Path(os.environ["PLUGIN"])
fails = []
def check(cond, msg):
    if not cond: fails.append(msg)

sd = home / "room-state"; sd.mkdir(parents=True)
CONV = "11111111-2222-3333-4444-555555555555"
rec = {"name": "p/gem", "kind": "gemini", "stateDir": str(sd), "channelId": "111", "root": str(home / "wt"), "sessionId": "old"}
ms.save_sessions([rec, {"name": "p/cx", "kind": "codex", "stateDir": str(home / "cx"), "channelId": "222"}])
def sess(): return next(x for x in ms.load_sessions() if x["name"] == "p/gem")
def room(on=True):
    if on: os.environ["DISCORD_STATE_DIR"] = str(sd)
    else: os.environ.pop("DISCORD_STATE_DIR", None)

COMMON = {"conversationId": CONV, "workspacePaths": [str(home / "wt")], "transcriptPath": str(home / "t.jsonl"),
          "modelName": "auto", "lastUserInput": "고쳐 줘", "cwd": str(home / "wt")}
def ev(name, **kw): return dict(COMMON, hookEventName=name, **kw)
def tool(cmd, name="run_command"): return ev("PreToolUse", toolCall={"id": "t1", "name": name, "args": {"CommandLine": cmd}}, stepIdx=3)

# 1) 방 밖 — 모든 이벤트가 기본값만, 기록은 그대로
room(False)
before = (home / "sessions.json").read_bytes() if (home / "sessions.json").exists() else b""
check(gh.handle("PreToolUse", tool("rm -rf $X/y")) == {"decision": "allow"}, "방 밖 PreToolUse 는 rm 이어도 allow")
check(gh.handle("Stop", ev("Stop", terminationReason="NO_TOOL_CALL")) == {"decision": "allow"}, "방 밖 Stop")
check(gh.handle("SessionStart", ev("SessionStart")) == {}, "방 밖 SessionStart 는 빈 출력")
check(gh.handle("PreInvocation", ev("PreInvocation", invocationNum=0)) == {}, "방 밖 PreInvocation 은 주입 없음")
check(sess()["sessionId"] == "old", "방 밖 SessionStart 가 기록을 안 건드린다")

# 2) 다른 종류 방의 상태 폴더여도 건드리지 않는다
os.environ["DISCORD_STATE_DIR"] = str(home / "cx")
check(gh.handle("SessionStart", ev("SessionStart")) == {} and gh.handle("PreToolUse", tool("rm -rf $X")) == {"decision": "allow"},
      "gemini 가 아닌 방은 무동작")

# 3) SessionStart — 대화 ID 를 방 기록에
room()
check(gh.handle("SessionStart", ev("SessionStart")) == {}, "SessionStart 출력은 비어 있다")
check(sess()["sessionId"] == CONV, "SessionStart: conversationId 를 sessionId 로")
check(gh.handle("SessionStart", ev("SessionStart", conversationId="not a uuid/../x")) == {} and sess()["sessionId"] == CONV, "이상한 ID 는 받지 않는다")

# 3-1) 하위 에이전트 — 방 대화가 살아 있는(presence 잠금) 동안 시작한 새 대화는 방 대화가 아니다(2026-12-06 pixel-game/gemini)
import fcntl
gh.PRESENCE = home / "presence"; gh.PRESENCE.mkdir()
SUB = "33333333-2222-3333-4444-555555555555"
held = open(gh.PRESENCE / f"{CONV}.lock", "w"); fcntl.flock(held, fcntl.LOCK_EX)
gh.handle("SessionStart", ev("SessionStart", conversationId=SUB))
check(sess()["sessionId"] == CONV, "방 대화가 살아 있으면 하위 대화 id 로 덮지 않는다")
seen_sub = []; _orig = ms.hook_stop; ms.hook_stop = lambda p: seen_sub.append(p)
gh.handle("Stop", ev("Stop", conversationId=SUB))
ms.hook_stop = _orig
check(not seen_sub, "하위 대화의 Stop 은 방 턴 끝으로 넘기지 않는다")
check(gh.handle("PreInvocation", ev("PreInvocation", conversationId=SUB, invocationNum=0)) == {} and not (sd / "turn-at").exists(),
      "하위 대화엔 방 규칙을 안 넣고 turn-at 도 안 적는다")
fcntl.flock(held, fcntl.LOCK_UN); held.close()
NEW = "44444444-2222-3333-4444-555555555555"
gh.handle("SessionStart", ev("SessionStart", conversationId=NEW))
check(sess()["sessionId"] == NEW, "방 대화가 닫혀 있으면(재시작해 새 대화) 새 id 를 받는다")
items = ms.load_sessions(); next(x for x in items if x["name"] == "p/gem")["sessionId"] = CONV; ms.save_sessions(items)

# 4) PreInvocation — 첫 호출·규칙이 안 들어간 대화에만, 대화당 한 번
inv = gh.handle("PreInvocation", ev("PreInvocation", invocationNum=0, initialNumSteps=0))
steps = inv.get("injectSteps") or []
check(len(steps) == 1 and mg.GEMINI_RULES in steps[0]["systemMessage"]["systemMessage"], "PreInvocation: 이어가기 첫 호출에 규칙을 systemMessage 로")
check(gh.handle("PreInvocation", ev("PreInvocation", invocationNum=0)) == {}, "같은 대화에 두 번 넣지 않는다")
OTHER = "99999999-2222-3333-4444-555555555555"
check((sd / "turn-at").is_file() and float((sd / "turn-at").read_text()) > 0, "PreInvocation(0) 이 turn-at 을 적는다(리뷰 I5)")
(sd / "turn-at").unlink()
check(gh.handle("PreInvocation", ev("PreInvocation", conversationId=OTHER, invocationNum=3)) == {} and not (sd / "turn-at").exists(), "첫 호출(0)이 아니면 안 넣고 turn-at 도 안 적는다")
check(gh.handle("PreInvocation", ev("PreInvocation", conversationId=OTHER, invocationNum=0, lastUserInput=mg.GEMINI_RULES + "\n시작")) == {},
      "첫 지시에 규칙이 이미 붙어 있으면(-i) 안 넣는다")
check(gh.handle("PreInvocation", ev("PreInvocation", conversationId=OTHER, invocationNum=0)) == {}, "그 대화는 넣은 것으로 친다")

# 5) PreToolUse — 항상 decision, 맨 변수 rm 은 deny + 이유
d = gh.handle("PreToolUse", tool("rm -rf $DIR/out"))
check(d.get("decision") == "deny" and "${VAR:?}" in d.get("reason", ""), "맨 변수 rm 은 deny + 고치는 법")
check(gh.handle("PreToolUse", tool('rm -rf "${DIR:?}/out"')) == {"decision": "allow"}, "${VAR:?} 꼴은 allow")
check(gh.handle("PreToolUse", tool("ls", name="view_file")) == {"decision": "allow"}, "다른 도구는 allow")
check(gh.handle("PreToolUse", {"hookEventName": "PreToolUse"}) == {"decision": "allow"}, "toolCall 이 없어도 allow")

# 6) Stop — 턴 끝 처리를 Claude 모양으로 번역해 넘긴다
seen = []
orig = ms.hook_stop
ms.hook_stop = lambda p: seen.append(p)
out = gh.handle("Stop", ev("Stop", terminationReason="NO_TOOL_CALL", executionNum=0, fullyIdle=True))
ms.hook_stop = orig
check(out == {"decision": "allow"}, "Stop 출력은 allow(계속시키지 않는다)")
check(seen and seen[0].get("transcript_path") == COMMON["transcriptPath"] and seen[0].get("session_id") == CONV and seen[0].get("cwd") == COMMON["cwd"],
      "Stop: transcript_path·session_id·cwd 로 번역")
def boom(p): raise RuntimeError("x")
ms.hook_stop = boom
check(gh.handle("Stop", ev("Stop")) == {"decision": "allow"}, "Stop 처리가 터져도 allow")
ms.hook_stop = orig

# 7) main — 깨진 입력·예외에도 항상 JSON 한 줄(PreToolUse 에 빈 출력은 거부로 처리된다)
def run_main(event, stdin):
    buf = io.StringIO(); old = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(stdin), buf
    try: gh.main(event)
    finally: sys.stdin, sys.stdout = old
    return buf.getvalue()
check(json.loads(run_main("PreToolUse", "깨진 입력")) == {"decision": "allow"}, "main: 깨진 입력 → allow")
check(json.loads(run_main("PreToolUse", json.dumps(tool("rm -rf $X")))).get("decision") == "deny", "main: rm 가드")
check(json.loads(run_main("SessionStart", "")) == {}, "main: SessionStart 는 {}")
check(json.loads(run_main("모르는이벤트", "{}")) == {}, "main: 모르는 이벤트는 {}")

# 8) MCP — 방 밖은 빈 도구, 방 안은 Discord 도구, 방 밖 호출은 거절
def mcp_call(*reqs):
    i = io.StringIO("\n".join(json.dumps(r) for r in reqs) + "\n"); o = io.StringIO()
    gh.mcp(i, o)
    return [json.loads(l) for l in o.getvalue().splitlines()]
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
room(False)
check(mcp_call(LIST)[0]["result"]["tools"] == [], "MCP 방 밖: 도구 목록이 비어 있다")
r = mcp_call({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "reply", "arguments": {}}})[0]["result"]
check(r["isError"] is True, "MCP 방 밖: 도구 호출은 거절")
room()
names = {t["name"] for t in mcp_call(LIST)[0]["result"]["tools"]}
check({"reply", "react", "edit_message", "fetch_messages", "download_attachment"} <= names, "MCP 방 안: Discord 도구 (%s)" % sorted(names))
os.environ["DISCORD_STATE_DIR"] = str(home / "cx")
check(mcp_call(LIST)[0]["result"]["tools"] == [], "MCP: gemini 방이 아니면 빈 도구")
os.environ.pop("DISCORD_STATE_DIR", None)
os.environ["MARINA_ROOM_KIND"] = "gemini"
check(mcp_call(LIST)[0]["result"]["tools"] == [], "MCP: 표식만 있고 상태 폴더가 없으면 빈 도구")
os.environ["DISCORD_STATE_DIR"] = str(home / "new-room-no-record")
check(len(mcp_call(LIST)[0]["result"]["tools"]) > 0, "MCP: 새 방(기록 전)은 표식으로 도구를 보인다")
os.environ.pop("MARINA_ROOM_KIND"); os.environ.pop("DISCORD_STATE_DIR")

# 9) CLI 진입점 — marina_session.py hook-gemini / mcp-chat-gemini (실제 프로세스, 방 밖)
env = {k: v for k, v in os.environ.items() if k not in ("DISCORD_STATE_DIR", "MARINA_ROOM_KIND")}
p = subprocess.run([sys.executable, ms.__file__, "hook-gemini", "PreToolUse"], input="깨진", text=True, capture_output=True, env=env, timeout=30)
check(p.returncode == 0 and json.loads(p.stdout) == {"decision": "allow"}, "CLI hook-gemini PreToolUse(방 밖): allow %r %r" % (p.stdout, p.stderr[-200:]))
p = subprocess.run([sys.executable, ms.__file__, "mcp-chat-gemini"], input=json.dumps(LIST) + "\n", text=True, capture_output=True, env=env, timeout=30)
check(p.returncode == 0 and json.loads(p.stdout.splitlines()[0])["result"]["tools"] == [], "CLI mcp-chat-gemini(방 밖): 빈 도구 %r" % p.stderr[-200:])

# 10) 플러그인 파일 모양
pj = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))
check(pj.get("name") == "marina", "plugin.json name")
mj = json.loads((PLUGIN / "mcp_config.json").read_text(encoding="utf-8"))
check("marina" in mj.get("mcpServers", {}), "mcp_config.json 에 marina 서버")
hj = json.loads((PLUGIN / "hooks.json").read_text(encoding="utf-8"))
h = next(iter(hj.values()))
check(set(h) >= {"SessionStart", "PreInvocation", "PreToolUse", "Stop"}, "hooks.json 이벤트: %s" % sorted(h))
check("hooks" in h["PreToolUse"][0] and "command" in h["Stop"][0], "hooks.json 구조: PreToolUse 는 matcher 묶음, 나머지는 평평")

# 11) 설치 코드 — 환경 변수로 켜지 않으면 아무것도 안 한다(가짜 agy 로만 확인, 진짜 agy 는 안 부른다)
fake = home / "fakebin"; fake.mkdir()
(fake / "agy").write_text('#!/bin/sh\necho "$@" >> "%s"\nif [ "$2" = list ]; then echo "$LISTED"; fi\n' % (home / "agy.log"))
(fake / "agy").chmod(0o755)
os.environ["PATH"] = f"{fake}:{os.environ['PATH']}"
os.environ.pop("MARINA_AGY_PLUGIN_INSTALL", None)
check(gh.install_plugin() == "disabled" and not (home / "agy.log").exists(), "install_plugin: 기본은 아무것도 안 한다")
os.environ["MARINA_AGY_PLUGIN_INSTALL"] = "1"
os.environ["LISTED"] = '[{"name": "marina"}]'
check(gh.install_plugin() == "present" and "install" not in (home / "agy.log").read_text(), "install_plugin: 이미 있으면 건너뜀")
os.environ["LISTED"] = "[]"
check(gh.install_plugin() == "installed" and f"plugin install {PLUGIN}" in (home / "agy.log").read_text(), "install_plugin: 없으면 설치")
os.environ.pop("MARINA_AGY_PLUGIN_INSTALL")

if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY

# 12) 입구 스크립트 — 방 밖이면 파이썬을 부르지 않고 기본값, 입구가 없거나 죽거나 비어도 PreToolUse 는 allow
ENTRY="$PLUGIN/bin/marina-agy"
[ -x "$ENTRY" ] || fail_msg="입구 스크립트 없음/실행 권한 없음"
[ -z "${fail_msg:-}" ] || { echo "FAIL: $fail_msg"; exit 1; }
SH_HOME="$MARINA_HOME/entry"; mkdir -p "$SH_HOME/bin"
MARK="$SH_HOME/ran"
stub() { printf '#!/bin/sh\ntouch "%s"\ncat >/dev/null\n%s\n' "$MARK" "$1" > "$SH_HOME/bin/marina-session-hook"; chmod +x "$SH_HOME/bin/marina-session-hook"; }
out() { MARINA_HOME="$SH_HOME" "$@"; }
expect() { [ "$1" = "$2" ] || { echo "FAIL: $3 — 기대 [$2] 실제 [$1]"; exit 1; }; }

stub 'echo "{\"decision\":\"deny\",\"reason\":\"x\"}"'
rm -f "${MARK:?}"
expect "$(echo '{}' | out "$ENTRY" hook PreToolUse)" '{"decision":"allow"}' "방 밖 PreToolUse 기본값"
expect "$(echo '{}' | out "$ENTRY" hook Stop)" '{"decision":"allow"}' "방 밖 Stop 기본값"
expect "$(echo '{}' | out "$ENTRY" hook SessionStart)" '{}' "방 밖 SessionStart 기본값"
[ ! -e "$MARK" ] || { echo "FAIL: 방 밖인데 입구를 불렀다"; exit 1; }
expect "$(echo '{}' | DISCORD_STATE_DIR=/x out "$ENTRY" hook PreToolUse)" '{"decision":"deny","reason":"x"}' "방 안이면 입구 출력을 그대로"
[ -e "$MARK" ] || { echo "FAIL: 방 안인데 입구를 안 불렀다"; exit 1; }
stub 'exit 1'
expect "$(echo '{}' | DISCORD_STATE_DIR=/x out "$ENTRY" hook PreToolUse)" '{"decision":"allow"}' "입구가 죽어도 PreToolUse allow"
stub 'true'
expect "$(echo '{}' | DISCORD_STATE_DIR=/x out "$ENTRY" hook PreToolUse)" '{"decision":"allow"}' "입구 출력이 비어도 PreToolUse allow"
expect "$(echo '{}' | DISCORD_STATE_DIR=/x out "$ENTRY" hook SessionStart)" '{}' "입구 출력이 비어도 SessionStart {}"
rm -f "${SH_HOME:?}/bin/marina-session-hook"
expect "$(echo '{}' | DISCORD_STATE_DIR=/x out "$ENTRY" hook PreToolUse)" '{"decision":"allow"}' "입구가 없어도 PreToolUse allow"
echo "PASS test-gemini-hooks"
