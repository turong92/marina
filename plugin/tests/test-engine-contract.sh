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
import marina_discord_tools as dt
import marina_discord_deliver as dd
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
_told, _where = root / "gemini-told.jsonl", mg.transcript_of
mg.transcript_of = lambda rec: _told
_told.write_text('{"type":"gemini","model":"gemini-3.8-flash"}\n{"type":"user"}\n')
check(mg.answered_by(grec) == {"model": "gemini-3.8-flash", "effort": ""}, "제미나이 답한 모델")
_told.write_text('{"type":"gemini","model":"gemini-3.8-flash"}\n{"type":"gemini","model":"gemini-4-neon"}\n')
check(mg.answered_by(grec) == {"model": "gemini-4-neon", "effort": ""}, "제미나이 바뀐 모델")
mg.transcript_of = _where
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

# ── 어댑터 뼈대(marina_engine) — 세 모듈이 REQUIRED 를 다 갖고, 기존 함수와 같은 값을 낸다 ──
import importlib
import marina_engine as me

check(me.REQUIRED == ("NAME", "PROGRAM", "PROC_NAMES", "argv", "launch", "env", "install", "boot_check",
                      "CAPTURE_ARGS", "busy", "input_empty", "selecting", "input_holds_text", "shells", "born_after",
                      "PUT_IN_LOCK", "put_text", "deliver_missed", "transcript_of", "ctx_percent", "answered_by", "unanswered_mid", "HAS_SUBAGENTS", "orphan_waits", "turn_busy",
                      "HAS_ACCOUNTS", "account_label", "usage_windows", "DISCORD_TOOLS", "discord_tool", "owns_hook", "hook_target",
                      "HAS_CHANNEL_PLUGIN", "HAS_ACCOUNT_FAILOVER", "WATCHES_PANE", "MENTION_BOT_CHANNEL_GUARD", "HAS_OWN_HUB", "is_dev_room", "config_holder",
                      "room_token_file", "tmux_account", "after_start", "adopt_live_session", "has_unanswered", "unanswered_on_resume", "promote_headless"), f"REQUIRED: {me.REQUIRED}")
check(me.TUI_REQUIRED == ("screen_of", "queued_count", "type_text", "rollout_of", "adopt_transcript", "refresh_transcript", "screen_accepted", "confirm_timeout"), f"TUI_REQUIRED: {me.TUI_REQUIRED}")
for modname in ("marina_codex", "marina_gemini"):
    for req in me.TUI_REQUIRED:
        check(callable(getattr(importlib.import_module(modname), req, None)), f"{modname}.{req} 없음(TUI_REQUIRED)")
check(mc.screen_accepted("Messages to be submitted\n  \u21b3 hello", "hello", 0, True, 0.0) and not mc.screen_accepted("hello", "hello", 0, True, 0.0)
      and mc.refresh_transcript(crec) is None and mg.adopt_transcript(grec, 0.0) is None, "코덱스 screen_accepted·refresh, 제미나이 adopt 는 없음")
check(me.ENGINES == {"claude": "marina_engine_claude", "codex": "marina_codex", "gemini": "marina_gemini"}, f"ENGINES: {me.ENGINES}")
# 엔진 모듈의 공개 이름(밑줄 없는 최상위) = 계약(REQUIRED·TUI_REQUIRED) + 모듈별 허용 목록. 새 공개 이름이 필요하면 흐름을 공통 모듈로 두고 입출력만 내는지부터 본다.
import ast
_EXTRA = {
    "marina_engine_claude": "chat_argv claude_argv claude_json_path ensure_trusted lobby_argv room_rules session_argv session_argv_simple write_settings",
    "marina_engine_claude_transcript": "adopt_live_session_id conversation_home find_transcript inbound_messages inbound_pairs sync_session_id transcript_path transcript_unanswered_mid unanswered",
    "marina_codex": "BUSY_STALE_S BUSY_TAIL CODEX_RULES DEFAULT_ACCOUNT DEFAULT_CATEGORY INBOUND_TAIL KIND LIVE_TIMEOUT_S LIVE_TTL_S PANE_BLOCKING PANE_BUSY_RE PANE_CONFIRM "
                    "PANE_INPUT_RE PANE_QUEUED PANE_TAIL RATE_TAIL RATE_TTL_S TURN_ERR_TAIL adopt_timing background_terminals codex_argv codex_cfg codex_env codex_home discover_sid "
                    "find_rollout hook_args hook_start inbound_ids inbound_pairs is_codex_payload is_room last_turn_error live_rate_limits mcp_args pane_busy rate_windows "
                    "room_from_env rules_args sessions_root shell_env_args trust_args turn_error_raw turn_from_terminal",
    "marina_gemini": "BUSY_STALE_S GCP_USD_PER_IMAGE GEMINI_RULES KIND PANE_BLOCKING QUEUED_HINT QUEUED_LINE TAIL TTL USD_KRW brain_root claude_windows clean_screen context_percent "
                     "gemini_argv gemini_env images_today inbound_ids inbound_pairs install_rules pane_busy parse_usage rate_windows screen_busy screen_idle",
}
for modname, extra in _EXTRA.items():
    _tree = ast.parse(Path(importlib.import_module(modname).__file__).read_text(encoding="utf-8"))
    _pub = set()
    for _n in _tree.body:
        if isinstance(_n, (ast.FunctionDef, ast.ClassDef)):
            _pub.add(_n.name)
        elif isinstance(_n, ast.Assign):
            _pub.update(t.id for t in _n.targets if isinstance(t, ast.Name))
        elif isinstance(_n, ast.AnnAssign) and isinstance(_n.target, ast.Name):
            _pub.add(_n.target.id)
    _stray = sorted(x for x in _pub if not x.startswith("_") and x not in set(me.REQUIRED) | set(me.TUI_REQUIRED) | set(extra.split()))
    check(not _stray, f"{modname} 에 계약·허용 목록 밖 공개 이름: {_stray}")
for ename, modname in me.ENGINES.items():
    m = importlib.import_module(modname)
    for req in me.REQUIRED:
        check(hasattr(m, req), f"{modname} 에 {req} 없음")
    check(getattr(m, "NAME", None) == ename, f"{modname}.NAME {getattr(m, 'NAME', None)!r} != {ename!r}")
    check(isinstance(getattr(m, "PROC_NAMES", None), tuple) and m.PROC_NAMES, f"{modname}.PROC_NAMES 가 비어 있음")
    for fn in ("argv", "launch", "env", "install", "boot_check", "busy", "input_empty", "selecting", "input_holds_text", "shells", "born_after", "put_text", "deliver_missed", "transcript_of", "ctx_percent", "answered_by", "unanswered_mid", "orphan_waits", "account_label", "usage_windows", "discord_tool", "owns_hook", "hook_target"):
        check(callable(getattr(m, fn, None)), f"{modname}.{fn} 호출 불가")

# engine_name: rec.engine → kind(codex·gemini) → "claude". engine_of 는 None 을 돌려주지 않는다
for rec, want in [(None, "claude"), ({}, "claude"), (dev_rec, "claude"), ({"kind": "chat"}, "claude"), ({"kind": "chat-lobby"}, "claude"),
                  (crec, "codex"), (grec, "gemini"), ({"engine": "gemini"}, "gemini"), ({"engine": "codex", "kind": ""}, "codex"),
                  ({"engine": "claude", "kind": "codex"}, "claude"), ({"engine": "nope", "kind": "codex"}, "codex"),
                  ({"engine": "nope"}, "claude")]:
    check(me.engine_name(rec) == want, f"engine_name({rec}) = {me.engine_name(rec)!r}, want {want!r}")
    check(me.engine_of(rec) is not None, f"engine_of({rec}) 가 None")
check(me.engine_of(crec) is mc and me.engine_of(grec) is mg, "engine_of 코덱스·제미나이 모듈")
ec = me.engine_of(dev_rec)
import marina_engine_claude_transcript as mect
check(ec.__name__ == "marina_engine_claude", f"engine_of 클로드: {ec.__name__}")
check((ec.NAME, ec.PROGRAM) == ("claude", "claude"), "클로드 NAME·PROGRAM")
check((mc.PROGRAM, mc.PROC_NAMES, mg.PROGRAM, mg.PROC_NAMES) == ("codex", ("codex",), "agy", ("agy",)), "코덱스·제미나이 PROGRAM·PROC_NAMES")

# argv — 어댑터가 기존 함수와 같은 값을 낸다
sdir_dev = T / "sd-dev"
rec_sid = dict(dev_rec, sessionId=SID)
# 클로드 argv 는 고정 스냅샷(어댑터가 어느 함수를 부르든 이 모양이어야 한다) — 같은 함수끼리 비교하지 않는다
same("클로드 argv 개발(sid 없음)", ec.argv(dev_rec, first="hi"), ["claude"] + TAIL + ["hi"])
same("클로드 argv 개발(sid)", ec.argv(rec_sid, first="hi"), ["claude", "--session-id", SID] + TAIL + ["hi"])
same("클로드 argv 개발 resume(기록 없음 → 새 sid)", ec.argv(rec_sid, resume=True), ["claude", "--session-id", SID] + TAIL)
chat_rec = dict(dev_rec, kind="chat", sessionId=SID)
same("클로드 argv 채팅", ec.argv(chat_rec, first="hi"), ["claude", "--session-id", SID] + chat_tail() + ["--", "hi"])
lob_rec = dict(dev_rec, kind="dev-lobby", sessionId=SID)
same("클로드 argv 로비 resume(기록 없음 → 새 sid)", ec.argv(lob_rec, resume=True), ["claude", "--session-id", SID] + chat_tail("<DEV_LOBBY_RULES>", ""))
# 대화 기록(transcript)이 있는 개발 방 — resume 이면 --resume SID, 기록 폴더(=방 root)에서 띄운다
tkey = __import__("re").sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(root)))
(T / "projects" / tkey).mkdir(parents=True)
(T / "projects" / tkey / f"{SID}.jsonl").write_text('{"cwd": "%s"}\n' % os.path.realpath(str(root)), encoding="utf-8")
os.environ["MARINA_CLAUDE_PROJECTS"] = str(T / "projects")
same("클로드 argv 개발 resume(기록 있음)", ec.argv(rec_sid, resume=True), ["claude", "--resume", SID] + TAIL)
check(ec.launch(rec_sid, resume=True)[0] == Path(os.path.realpath(str(root))), "클로드 launch 기록 있음 → 기록 폴더")
same("클로드 argv 개발 비resume(기록 있음 → 새로 fork 아님, 같은 sid 로 다시 새 대화)", ec.argv(rec_sid, first="hi"),
     ["claude", "--session-id", SID] + TAIL + ["hi"])
del os.environ["MARINA_CLAUDE_PROJECTS"]
# launch = (띄울 폴더, argv) — session_launch 가 어댑터로 가는 길. 코덱스·제미나이 폴더는 방 root
for resume in (False, True):
    check(ms.session_launch(crec, resume, "hi") == (root, mc.codex_argv(crec, resume, "hi")), f"session_launch 코덱스 resume={resume}")
    check(ms.session_launch(grec, resume, "hi") == (root, mg.gemini_argv(grec, resume, "hi")), f"session_launch 제미나이 resume={resume}")
    check(ms.session_launch(rec_sid, resume, "hi") == ms._claude_launch(rec_sid, resume, "hi"), f"session_launch 클로드 resume={resume}")
    check(mc.argv(crec, first="hi", resume=resume) == mc.codex_argv(crec, resume, "hi"), f"코덱스 argv resume={resume}")
    check(mg.argv(grec, first="hi", resume=resume) == mg.gemini_argv(grec, resume, "hi"), f"제미나이 argv resume={resume}")

# 상태 묶음 — 화면 캡처 옵션(제미나이만 색 코드 빼기)·셸 수·턴 하한이 옮기기 전 분기와 같다
check((ec.CAPTURE_ARGS, mc.CAPTURE_ARGS, mg.CAPTURE_ARGS) == (("-e",), ("-e",), ()), "CAPTURE_ARGS")
check(mg.shells("x") == 0 and ec.born_after("x") == 0.0, "제미나이 셸 0 · 클로드 born_after 0")
check(ec.input_holds_text("", "hi") is not True and mc.input_holds_text("", "hi") is False and mg.input_holds_text("", "hi") is False, "input_holds_text 호출 꼴")

# 말 넣기 묶음 — 클로드만 잠금 밖에서 넣고, 못 받은 글은 클로드가 "alive"(채널 플러그인이 받는다)
check((ec.PUT_IN_LOCK, mc.PUT_IN_LOCK, mg.PUT_IN_LOCK) == (False, True, True), "PUT_IN_LOCK")
check(ec.deliver_missed(dev_rec, {}, "1", "") == "alive", "클로드 deliver_missed alive")
check(mg.deliver_missed.__module__ == "marina_gemini" and callable(mc.deliver_missed), "deliver_missed 제미나이는 코덱스 본문에 위임")

# 기록 묶음 — 엔진별 기록 위치·컨텍스트 %·못 답한 글이 옮기기 전 호출부와 같다(기록 없음 → None)
import marina_discord_bot as mb
import marina_discord_failover
import marina_board
check(mb._session_transcript(crec) == mc.rollout_of(crec) and mc.transcript_of(crec) == mc.rollout_of(crec), "코덱스 transcript_of")
check(mb._session_transcript(grec) == mg.transcript_of(grec) and mg.ctx_percent(grec) is None and mc.ctx_percent(crec) is None, "제미나이 transcript·% 기록 없음")
import pathlib
_orig_isfile = pathlib.Path.is_file
def _eacces(self):
    raise PermissionError(13, "denied")
pathlib.Path.is_file = _eacces
try:
    check(mg.transcript_of({"sessionId": "abc"}) is None and mb._session_transcript(grec) is None, "제미나이 transcript_of: OSError(EACCES) → None")
    try:
        mg._transcript_raw({"sessionId": "abc"}); check(False, "모듈 안 호출(_transcript_raw)은 OSError 그대로")
    except OSError:
        check(True, "")
finally:
    pathlib.Path.is_file = _orig_isfile
check(mb._ctx_percent(crec) is None and mb._ctx_percent(grec) is None, "_ctx_percent 어댑터 경유")

# 하위 에이전트 묶음 — 클로드만 서브에이전트 기록(subagents/)이 있다. 코덱스·제미나이는 옛 호출부처럼 건너뛴다(빈 목록)
check((ec.HAS_SUBAGENTS, mc.HAS_SUBAGENTS, mg.HAS_SUBAGENTS) == (True, False, False), "HAS_SUBAGENTS")
check(mc.orphan_waits(Path("/nonexistent/x.jsonl"), 0.0) == [] and mg.orphan_waits(Path("/nonexistent/x.jsonl"), 0.0) == [], "코덱스·제미나이 orphan_waits 빈 목록")
check(ec.orphan_waits(Path("/nonexistent/x.jsonl"), 0.0) == marina_discord_failover.orphan_waits(Path("/nonexistent/x.jsonl"), 0.0) == [], "클로드 orphan_waits 는 bot 스캔 위임")
_seen = []
_real = marina_discord_failover.orphan_waits
marina_discord_failover.orphan_waits = lambda tr, now: _seen.append(tr) or []       # 시험이 marina_discord_failover.orphan_waits 를 갈아 끼워도 어댑터가 따라온다
ec.orphan_waits(Path("/x"), 1.0)
marina_discord_failover.orphan_waits = _real
check(_seen == [Path("/x")], "클로드 orphan_waits 가 부를 때 marina_discord_failover.orphan_waits 를 찾는다")
_ticked = []
_real_load = ms.load_sessions
ms.load_sessions = lambda: [crec, grec, dict(dev_rec, stateDir=str(T), tmux="dev-t")]
marina_discord_failover.orphan_wait_tick(now=1.0, transcript=lambda r: _ticked.append(str(r.get("tmux") or r.get("kind"))) or None)
ms.load_sessions = _real_load
check(_ticked == ["dev-t"], f"orphan_wait_tick 은 클로드 방만 훑는다: {_ticked}")

# 계정·사용량·도구 묶음 — 갈아타기 전 호출부와 같은 값
check((ec.HAS_ACCOUNTS, mc.HAS_ACCOUNTS, mg.HAS_ACCOUNTS) == (True, True, False), "HAS_ACCOUNTS")
check(mc.account_label(crec, "b") == ("코덱스", True), "코덱스 account_label")
check(ec.account_label(dev_rec, ms.ACCOUNT_DEFAULT) == (ms.account_label(ms.ACCOUNT_DEFAULT), False), "클로드 기본 계정은 표시 안 함")
check(ec.account_label(dev_rec, "b") == (ms.account_label("b"), True), "클로드 다른 계정은 표시")
_w = [{"label": "x", "usedPercent": 1.0}]
_rc, _rg, _cu = mc.rate_windows, mg.rate_windows, marina_board.claude_usage
mc.rate_windows = lambda recs, account, now=None: [dict(_w[0], account=account)]
mg.rate_windows = lambda run=None, wait=False: _w
marina_board.claude_usage = lambda: _w
_lc = ms.load_config
ms.load_config = lambda: {}
check(mc.usage_windows("c")[0]["account"] == "c" and mc.usage_windows()[0]["account"] == mc.DEFAULT_ACCOUNT, "코덱스 usage_windows 계정")
ms.load_config = _lc
check(mg.usage_windows() == _w and ec.usage_windows() == _w, "제미나이·클로드 usage_windows 위임(부를 때 찾는다)")
mc.rate_windows, mg.rate_windows, marina_board.claude_usage = _rc, _rg, _cu
# 클로드 usage_windows 는 계정을 본다 — 기본(a)·빈 값은 claude_usage, 토큰 계정은 token_windows, 토큰 없으면 []
import marina_discord_usage as _du
_tf, _tw = ms.account_token_file, _du.token_windows
ms.account_token_file = lambda n: None
check(ec.usage_windows("b") == [], "클로드 b: 토큰 없으면 빈 목록")
ms.account_token_file = lambda n: Path("/x/tok")
_du.token_windows = lambda n, f, d: [{"label": "b-" + n}]
marina_board.claude_usage = lambda: _w
check(ec.usage_windows("b") == [{"label": "b-b"}] and ec.usage_windows(ms.ACCOUNT_DEFAULT) == _w and ec.usage_windows("") == _w, "클로드 usage_windows 계정별")
ms.account_token_file, _du.token_windows, marina_board.claude_usage = _tf, _tw, _cu
# DISCORD_TOOLS — 코덱스·제미나이는 같은 한 벌, 클로드는 공식 플러그인이라 없음. 제미나이 discord_tool 은 코덱스에 위임
check(ec.DISCORD_TOOLS == [] and mc.DISCORD_TOOLS and mc.DISCORD_TOOLS is dt.DISCORD_TOOLS and mg.DISCORD_TOOLS is dt.DISCORD_TOOLS, "DISCORD_TOOLS")
_dtool = dt.discord_tool
dt.discord_tool = lambda rec, name, args: f"dt:{name}"
check(mg.discord_tool(grec, "reply", {}) == "dt:reply" and mc.discord_tool(grec, "reply", {}) == "dt:reply", "코덱스·제미나이 discord_tool 은 공통 도구 모듈로 위임")
dt.discord_tool = _dtool
try:
    ec.discord_tool(dev_rec, "reply", {})
    check(False, "클로드 discord_tool 은 거절")
except ms.SessionError as exc:
    check("없는 도구: reply" in str(exc), f"거절 문구 {exc}")
check(me.engine_by_name("codex") is mc and me.engine_of(crec) is mc, "engine_by_name")
check(ms.chat_tools_for(crec)[-len(mc.DISCORD_TOOLS):] == mc.DISCORD_TOOLS and not any(t in ms.chat_tools_for(dev_rec) for t in mc.DISCORD_TOOLS), "chat_tools_for 코덱스만 더함")
check(ms.chat_tools_for(grec)[-len(mc.DISCORD_TOOLS):] == mc.DISCORD_TOOLS and sum(t in mc.DISCORD_TOOLS for t in ms.chat_tools_for(grec)) == len(mc.DISCORD_TOOLS), "제미나이 도구는 한 번만")
# 훅 입력 → 엔진·방: 코덱스(rollout-*) 는 상태 폴더로만, 그 밖은 클로드 길(상태 폴더, 없으면 cwd — 제미나이·채팅 방은 제외)
cx_pl, cl_pl = {"transcript_path": "/a/rollout-1.jsonl", "cwd": str(root)}, {"transcript_path": "/a/u.jsonl", "cwd": str(root)}
check(me.engine_of_payload(cx_pl) is mc and me.engine_of_payload(cl_pl) is ec and me.engine_of_payload({}) is ec, "engine_of_payload")
_old = os.environ.get("DISCORD_STATE_DIR")
os.environ["DISCORD_STATE_DIR"] = ""
_items = [grec, dev_rec]
check(ec.hook_target(cl_pl, _items) is dev_rec and mc.hook_target(cx_pl, _items) is None, "cwd 짐작: 클로드만 · 제미나이 방 제외")
os.environ["DISCORD_STATE_DIR"] = str(sd)
check(mc.hook_target(cx_pl, [dev_rec, crec]) is crec and ms._hook_target(cx_pl, [dev_rec, crec]) is crec, "코덱스 훅: 상태 폴더 + 코덱스 방")
check(ec.hook_target(cl_pl, [dict(dev_rec, stateDir=str(sd))])["task"] == "feat/x", "클로드 훅: 상태 폴더")
if _old is None: del os.environ["DISCORD_STATE_DIR"]
else: os.environ["DISCORD_STATE_DIR"] = _old

# env — 갈아타기 전 호출부(codex_env·gemini_env·session_env·chat_env)와 같은 값
sdir_dev.mkdir()
for rec in (dict(dev_rec, stateDir=str(sdir_dev)),):
    check(ec.env(rec) == ms.session_env(sdir_dev), "클로드 env 개발")
check(ec.env(dict(chat_rec, stateDir=str(sdir_dev))) == ms.chat_env(sdir_dev), "클로드 env 채팅")
check(ec.env(dict(lob_rec, stateDir=str(sdir_dev))) == ms.chat_env(sdir_dev), "클로드 env 로비")
check(mc.env(crec) == mc.codex_env(sd, mc.DEFAULT_ACCOUNT), "코덱스 env")
check(mc.env(dict(crec, codexAccount="c")) == mc.codex_env(sd, "c"), "코덱스 env 계정")
check(mg.env(grec) == mg.gemini_env(sd), "제미나이 env")

# install — 클로드는 write_settings 와 같은 파일, 코덱스·제미나이는 방 폴더에 아무것도 안 쓴다
for kind, rec in (("dev", dev_rec), ("chat", dict(dev_rec, kind="chat")), ("dev-lobby", dict(dev_rec, kind="dev-lobby")),
                  ("chat-lobby", dict(dev_rec, kind="chat-lobby"))):
    rec = dict(rec, channelId="123")
    a, b = T / f"inst-a-{kind}", T / f"inst-b-{kind}"
    a.mkdir(); b.mkdir()
    chat = rec.get("kind") in ms.CHAT_KINDS
    guard = b / "inbox" if rec.get("kind") == "dev-lobby" else root
    ms.write_settings(b, chat_root=guard if chat else None, lobby=rec.get("kind") in ms.LOBBY_KINDS, room="123")
    ec.install(rec, a)
    got = (a / "settings.json").read_text().replace(str(a), "<S>") if (a / "settings.json").is_file() else None   # 상태 폴더 경로만 다르다
    check(got is not None and got == (b / "settings.json").read_text().replace(str(b), "<S>"), f"클로드 install {kind}")
before = sorted(p.name for p in root.iterdir())
check(mc.install(crec, sd) is None and mg.install(grec, sd) is None, "코덱스·제미나이 install 은 None")
check(sorted(p.name for p in root.iterdir()) == before, "코덱스·제미나이 install 이 방 폴더에 쓰지 않음")

# boot_check — 클로드는 막는 화면 검사가 없다("" = 지금 클로드 흐름과 같음). 코덱스·제미나이는 기존 함수 그대로
check(ec.boot_check("no-such-tmux") == "", "클로드 boot_check 는 \"\"")
check(mc.boot_check.__module__ == "marina_codex" and mg.boot_check.__module__ == "marina_gemini", "boot_check 는 기존 함수")

# ── E3a: 방 종류 게이트·판정을 어댑터 이름으로(ms.is_codex·is_gemini·agent_mod 대신) ──
for _n in ("HAS_CHANNEL_PLUGIN", "HAS_ACCOUNT_FAILOVER", "WATCHES_PANE"):
    check((getattr(ec, _n), getattr(mc, _n), getattr(mg, _n)) == (True, False, False), _n)
check((ec.MENTION_BOT_CHANNEL_GUARD, mc.MENTION_BOT_CHANNEL_GUARD, mg.MENTION_BOT_CHANNEL_GUARD) == (True, True, False), "MENTION_BOT_CHANNEL_GUARD")
check((ec.HAS_OWN_HUB, mc.HAS_OWN_HUB, mg.HAS_OWN_HUB) == (False, True, False), "HAS_OWN_HUB")
check(not hasattr(ms, "agent_mod") and not hasattr(ms, "is_codex") and not hasattr(ms, "is_gemini"), "ms 에 방 종류 판정 함수가 남지 않음")
check(mc.is_room(crec) and not mc.is_room(dev_rec) and not mc.is_room(grec) and not mc.is_room(None), "코덱스 is_room")
# 개발 방 판정 — 클로드는 kind 없음만, 코덱스·제미나이는 늘
check((ec.is_dev_room(dev_rec), ec.is_dev_room({"kind": "chat"}), ec.is_dev_room({"kind": "dev-lobby"}), mc.is_dev_room(crec), mg.is_dev_room(grec))
      == (True, False, False, True, True), "is_dev_room")
check((ms._is_dev_room(dev_rec), ms._is_dev_room({"kind": "chat"}), ms._is_dev_room(crec), ms._is_dev_room(grec)) == (True, False, True, True), "ms._is_dev_room")
# 설정 자리 — 클로드·제미나이는 프로젝트, 코덱스는 최상위 "codex"(기본값을 채워 cfg 에 건다)
_cfg = {"projects": {"p": {"categoryId": "1"}}, "codex": {"categoryId": "9"}}
check(ec.config_holder(_cfg, dev_rec) is _cfg["projects"]["p"] and mg.config_holder(_cfg, grec) is _cfg["projects"]["p"], "클로드·제미나이 config_holder 는 프로젝트")
_h = mc.config_holder(_cfg, crec)
check(_h is _cfg["codex"] and _h["categoryId"] == "9" and _h["account"] == mc.DEFAULT_ACCOUNT, "코덱스 config_holder 는 cfg['codex']")
try:
    ec.config_holder({"projects": {}}, dev_rec)
    check(False, "프로젝트가 없으면 SessionError")
except ms.SessionError:
    pass
check(ec.room_token_file({}, "p") is None and mc.room_token_file({}, "p") is None and mg.room_token_file.__module__ == "marina_gemini", "room_token_file")
check((ec.tmux_account(dev_rec), mc.tmux_account(crec), mc.tmux_account(dict(crec, codexAccount="c")), mg.tmux_account(grec))
      == ("", mc.DEFAULT_ACCOUNT, "c", "gemini"), "tmux_account")
# 띄운 뒤 sid 줍기 — 코덱스만, sid 가 아직 없을 때만
_seen = []
_aas = dd.adopt_after_start
dd.adopt_after_start = lambda rec, t: _seen.append((rec.get("task"), t))
mc.after_start(dict(crec, sessionId=""), 5.0); mc.after_start(crec, 6.0); ec.after_start(dev_rec, 7.0); mg.after_start(grec, 8.0)
dd.adopt_after_start = _aas
check(_seen == [("feat/x", 5.0)], f"after_start: {_seen}")
_adopted = []
_ala = mect.adopt_live_session_id
mect.adopt_live_session_id = lambda rec: _adopted.append(rec.get("task"))
ec.adopt_live_session(dev_rec); mc.adopt_live_session(crec); mg.adopt_live_session(grec)
mect.adopt_live_session_id = _ala
check(_adopted == ["feat/x"], f"adopt_live_session 은 클로드만: {_adopted}")
# 못 답한 지시 — 클로드는 mect.unanswered, 코덱스·제미나이는 자기 unanswered_mid(replied.json 기준)
_ms_un, _mg_un, _mc_un = mect.unanswered, mg.unanswered_mid, mc.unanswered_mid
mect.unanswered = lambda tr: str(tr) == "yes"
mc.unanswered_mid = lambda rec, tr: "5" if str(tr) == "codex-yes" else ""
mg.unanswered_mid = lambda rec, tr: "7" if str(tr) == "yes" else ""
check([ec.has_unanswered(dev_rec, Path(x)) for x in ("yes", "no")] == [True, False] and not ec.has_unanswered(dev_rec, None), "클로드 has_unanswered")
check([mc.has_unanswered(crec, Path(x)) for x in ("codex-yes", "yes")] == [True, False] and not mc.has_unanswered(crec, None), "코덱스 has_unanswered 는 코덱스 unanswered_mid")
check([mg.has_unanswered(grec, Path(x)) for x in ("yes", "no")] == [True, False] and not mg.has_unanswered(grec, None), "제미나이 has_unanswered 는 unanswered_mid")
# 다시 띄운 뒤 이어받을 글 — 클로드는 sid 기록, 코덱스·제미나이는 rollout
_ft, _ro, _mcu = mect.find_transcript, mc.rollout_of, mc.unanswered_mid
mect.find_transcript = lambda sid: Path("yes") if sid == "abc" else None
mc.rollout_of = lambda rec: Path("yes"); mc.unanswered_mid = lambda rec, tr: "9"
check(ec.unanswered_on_resume(dict(dev_rec, sessionId="abc")) is True and ec.unanswered_on_resume(dict(dev_rec, sessionId="")) is False
      and ec.unanswered_on_resume(dict(dev_rec, sessionId="zzz")) is False, "클로드 unanswered_on_resume")
check(mc.unanswered_on_resume(crec) is True, "코덱스 unanswered_on_resume")
mect.find_transcript, mc.rollout_of, mc.unanswered_mid, mect.unanswered, mg.unanswered_mid = _ft, _ro, _mc_un, _ms_un, _mg_un
# 옛 헤드리스 기록 승격 — 제미나이만 하고, tmux·상태 폴더가 이미 있으면 아무것도 안 한다
_before = dict(grec, tmux="t", stateDir=str(sd))
check(mg.promote_headless(_before) is None and ec.promote_headless(dev_rec) is None and mc.promote_headless(crec) is None, "promote_headless")
check(ms._promote_headless(_before) is None, "ms._promote_headless 는 엔진에 맡긴다")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails))
    sys.exit(1)
PY
echo "PASS test-engine-contract"
