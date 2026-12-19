#!/usr/bin/env bash
# 엔진 계약 — 엔진 나누기(docs/handoff/2026-12-18-engine-split-spec.md 9절 S0·S1)의 안전망.
# 클로드(개발·채팅·로비·resume·새 sid)·코덱스·제미나이가 지금 띄우는 argv 를 스냅샷으로 못 박는다.
# 엔진 코드를 어댑터로 옮기는 동안 이 시험이 계속 통과해야 한다(동작 변화 0).
# 긴 규칙 글(CHANNEL_RULES 등)은 이름표로 바꿔 비교한다 — 글 내용이 아니라 인자의 모양·순서를 지킨다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
SCRIPTS="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../scripts" && pwd -P)"

# 실 홈·실 클로드·실 코덱스 설정을 건드리지 않게 전부 임시로
_tr="${TMPDIR:-/tmp}"; T="$(mktemp -d "${_tr%/}/engine-contract.XXXXXX")"
trap 'rm -rf "${T:?}"' EXIT
export HOME="$T/home" CLAUDE_CONFIG_DIR="$T/claude" CODEX_HOME="$T/codex" MARINA_CHANNELS_DIR="$T/ch" MARINA_CLAUDE_JSON="$T/home/.claude.json"
mkdir -p "$HOME" "$CLAUDE_CONFIG_DIR" "$CODEX_HOME" "$MARINA_CHANNELS_DIR" "$T/wt"
echo '{"projects":{}}' > "$MARINA_CLAUDE_JSON"     # 채팅 argv 가 inbox 를 신뢰 등록한다 — 임시 파일에
export T

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import os, sys
from pathlib import Path
import marina_session as ms
import marina_codex as mc
import marina_gemini as mg

T = Path(os.environ["T"])
CH = str(ms.channels_root())
fails = []


def check(cond, msg):
    if not cond:
        fails.append(msg)


def norm(argv):
    """경로(임시 폴더)·긴 글을 이름표로 — 인자 모양만 비교한다."""
    named = {ms.CHANNEL_RULES: "<CHANNEL_RULES>", ms.CHAT_RULES: "<CHAT_RULES>", ms.LOBBY_RULES: "<LOBBY_RULES>",
             ms.DEV_LOBBY_RULES: "<DEV_LOBBY_RULES>", mg.GEMINI_RULES: "<GEMINI_RULES>"}
    out = []
    for a in argv:
        for text, tag in named.items():
            a = a.replace(text, tag)
        if a.startswith(("mcp_servers.marina=", "developer_instructions=", "hooks=")):
            out.append(a.split("=", 1)[0] + "=<...>")      # 설치 경로·긴 글이 든다 — 키만
            continue
        for src, dst in ((CH, "<CH>"), (os.path.realpath(str(T)), "<T>"), (str(T), "<T>")):
            a = a.replace(src, dst)
        out.append(a)
    return out


def same(label, got, want):
    got = norm(got)
    check(got == want, f"{label}\n    got : {got}\n    want: {want}")


PL = "plugin:discord@claude-plugins-official"
SD = "<CH>/discord-p-feat-x"
SID = "11111111-1111-4111-8111-111111111111"
FROM = "22222222-2222-4222-8222-222222222222"
TAIL = ["--channels", PL, "--remote-control", "p/feat/x", "--append-system-prompt", "<CHANNEL_RULES>",
        "--mcp-config", f"{SD}/mcp.json", "--settings", f"{SD}/settings.json"]

# ── 클로드 · 개발 방 ──
same("개발 새로(sid 없음)", ms.claude_argv("p", "feat/x"), ["claude"] + TAIL)
same("개발 --continue", ms.claude_argv("p", "feat/x", resume=True), ["claude", "--continue"] + TAIL)
same("개발 새 sid + 첫 지시", ms.claude_argv("p", "feat/x", session_id=SID, first="hi"),
     ["claude", "--session-id", SID] + TAIL + ["hi"])
same("개발 resume sid", ms.claude_argv("p", "feat/x", resume=True, session_id=SID), ["claude", "--resume", SID] + TAIL)
same("개발 fork", ms.claude_argv("p", "feat/x", session_id=SID, from_id=FROM),
     ["claude", "--resume", FROM, "--fork-session", "--session-id", SID] + TAIL)

# ── 클로드 · 채팅 ──
def chat_tail(rules="<CHAT_RULES>", tools=ms.CHAT_TOOLS):
    return ["--channels", PL, "--restricted", "--remote-control", "p/feat/x", "--permission-mode", "dontAsk",
            "--tools", tools, "--add-dir", f"{SD}/inbox", "--append-system-prompt", rules,
            "--mcp-config", f"{SD}/mcp.json", "--settings", f"{SD}/settings.json", "--disallowedTools", "AskUserQuestion"]


same("채팅 새 sid", ms.chat_argv("p", "feat/x", SID), ["claude", "--session-id", SID] + chat_tail())
same("채팅 resume", ms.chat_argv("p", "feat/x", SID, resume=True), ["claude", "--resume", SID] + chat_tail())
same("채팅 fork + 첫 지시", ms.chat_argv("p", "feat/x", SID, from_id=FROM, first="hi"),
     ["claude", "--resume", FROM, "--fork-session", "--session-id", SID] + chat_tail() + ["--", "hi"])

# ── 클로드 · 로비 ──
same("로비(채팅)", ms.lobby_argv("p", "feat/x", SID), ["claude", "--session-id", SID] + chat_tail("<LOBBY_RULES>", ""))
same("로비(개발) resume", ms.lobby_argv("p", "feat/x", SID, resume=True, dev=True),
     ["claude", "--resume", SID] + chat_tail("<DEV_LOBBY_RULES>", ""))

# ── 클로드 · 방 기록에서(session_argv) ──
root = T / "wt"
dev_rec = {"project": "p", "task": "feat/x", "root": str(root)}
same("기록 개발 sid 없음", ms.session_argv(dev_rec), ["claude"] + TAIL)
same("기록 개발 resume(대화 기록 없음 → 새로)", ms.session_argv(dev_rec, resume=True), ["claude"] + TAIL)
same("기록 개발 sid, 기록 파일 없음 → 새 sid", ms.session_argv(dict(dev_rec, sessionId=SID)),
     ["claude", "--session-id", SID] + TAIL)
same("기록 채팅 새 sid", ms.session_argv(dict(dev_rec, kind="chat", sessionId=SID)),
     ["claude", "--session-id", SID] + chat_tail())
same("기록 로비", ms.session_argv(dict(dev_rec, kind="chat-lobby", sessionId=SID)),
     ["claude", "--session-id", SID] + chat_tail("<LOBBY_RULES>", ""))

# ── 코덱스 ──
sd = T / "sd"
crec = {"project": "p", "task": "feat/x", "sessionId": "abc", "stateDir": str(sd), "root": str(root), "kind": "codex"}
CX_HEAD = ["-C", "<T>/wt", "-a", "never", "-c", "check_for_update_on_startup=false",
           "-c", 'projects={"<T>/wt"={trust_level="trusted"}}', "--dangerously-bypass-hook-trust"]
mh = norm([str(ms.marina_home())])[0]        # MARINA_HOME 은 harness 가 정한 경로
CX_TAIL = ["-c", "mcp_servers.marina=<...>",
           "-c", 'shell_environment_policy.set.DISCORD_STATE_DIR="<T>/sd"',
           "-c", f'shell_environment_policy.set.MARINA_HOME="{mh}"']
CX_TAIL += ["-c", 'shell_environment_policy.set.MARINA_ROOM_KIND="codex"',
            "-c", 'shell_environment_policy.set.MARINA_CHANNELS_DIR="<CH>"',
            "-c", "developer_instructions=<...>", "-c", "hooks=<...>"]
same("코덱스 새로(sid 있어도 resume 아니면 새 대화)", mc.codex_argv(crec), ["codex"] + CX_HEAD + CX_TAIL)
same("코덱스 resume", mc.codex_argv(crec, True), ["codex", "resume", "abc"] + CX_HEAD + CX_TAIL)
same("코덱스 sid 없이 resume → 새 대화", mc.codex_argv(dict(crec, sessionId=""), True), ["codex"] + CX_HEAD + CX_TAIL)
same("코덱스 첫 지시", mc.codex_argv(crec, False, "hi"), ["codex"] + CX_HEAD + CX_TAIL + ["hi"])
cenv = mc.codex_env(sd, "b")
check(cenv == {"DISCORD_STATE_DIR": str(sd), "MARINA_HOME": str(ms.marina_home()), "MARINA_ROOM_KIND": "codex",
               "MARINA_CHANNELS_DIR": CH, "CODEX_HOME": str(ms.marina_home() / "accounts" / "codex-b")},
      f"코덱스 env: {cenv}")

# ── 제미나이 ──
grec = {"project": "p", "task": "feat/x", "sessionId": "abc", "stateDir": str(sd), "root": str(root), "kind": "gemini"}
GM = ["agy", "--dangerously-skip-permissions"]
same("제미나이 새로", mg.gemini_argv(grec), GM)
same("제미나이 모델", mg.gemini_argv(dict(grec, model="m1")), GM + ["--model", "m1"])
same("제미나이 resume", mg.gemini_argv(grec, True), GM + ["--conversation", "abc"])
same("제미나이 sid 없이 resume", mg.gemini_argv(dict(grec, sessionId=""), True), GM)
same("제미나이 첫 지시(tmux 없음 → -i 에 규칙+지시)", mg.gemini_argv(grec, False, "hi"),
     GM + ["-i", "<GEMINI_RULES>\nhi"])
same("제미나이 첫 지시(tmux 있음 → 대기 파일로, argv 엔 없음)", mg.gemini_argv(dict(grec, tmux="t1"), False, "hi"), GM)
check(mg._pending_first("t1").read_text(encoding="utf-8") == mg.GEMINI_RULES + "\nhi", "제미나이 첫 지시 대기 파일 내용")
genv = mg.gemini_env(sd)
check(genv == {"DISCORD_STATE_DIR": str(sd), "MARINA_HOME": str(ms.marina_home()), "MARINA_ROOM_KIND": "gemini",
               "MARINA_CHANNELS_DIR": CH}, f"제미나이 env: {genv}")

# ── 갈림길(agent_mod): 클로드·채팅은 None, 코덱스·제미나이는 각자 모듈 ──
check(ms.agent_mod(dev_rec) is None and ms.agent_mod({"kind": "chat"}) is None, "agent_mod 클로드 방은 None")
check(ms.agent_mod(crec) is mc and ms.agent_mod(grec) is mg, "agent_mod 코덱스·제미나이")

if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
PY
echo "PASS test-engine-contract"
