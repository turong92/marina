"""멘션 봇(@클로드·@코덱스·@제미나이) — 멘션된 글 하나를 받아 그 LLM 을 읽기 전용으로 한 번 돌리고 그 봇 이름으로 스레드에 답한다.
설계: docs/superpowers/specs/2026-12-03-mention-bots-design.md (형 2026-12-03 승인).
듣기는 marina-discord-bot/mention.ts(세 봇 로그인)가 하고, 판단은 전부 여기서 한다.
  handle — 멘션 처리(대상 방·핑퐁 예산·실행·게시)
  gate   — 방 세션 UserPromptSubmit 훅: 다른 봇만 멘션한 글은 방이 받지 않는다
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import marina_session as ms  # noqa: E402

LLMS = ("claude", "codex", "gemini")
NAMES = {"claude": "클로드", "codex": "코덱스", "gemini": "제미나이"}
HOP_LIMIT = 10                      # 사람 말 한 번에 봇→봇 멘션 상한(형 2026-12-03, OpenAI Agents SDK max_turns 10)
HISTORY = 30                        # 프롬프트에 넣는 스레드 지난 글 수
RUN_TIMEOUT = 900
MSG_MAX = 1900
CONTINUE = "계속할까?"


# ── 설정·기록 ──────────────────────────────────────────────────────────────

def token_file(llm: str) -> Path:
    cfg = _cfg()
    custom = ((cfg.get("mentionBots") or {}).get(llm) or {}).get("tokenFile") if isinstance(cfg.get("mentionBots"), dict) else None
    return Path(str(custom)).expanduser() if custom else ms.channels_root() / f"discord-token-{llm}.env"


def available() -> Dict[str, str]:
    """토큰 파일이 있는 봇 → 토큰. 없으면 그 봇은 안 뜬다."""
    out = {}
    for llm in LLMS:
        p = token_file(llm)
        if p.is_file():
            try:
                out[llm] = ms.read_token_file(p)
            except ms.SessionError:
                pass
    return out


def _cfg() -> Dict[str, Any]:
    try:
        return ms.load_config()
    except ms.SessionError:
        return {}


def _state_path() -> Path:
    return ms.marina_home() / "mention-state.json"


def _ids_path() -> Path:
    return ms.marina_home() / "mention-bots.json"


def _read(p: Path) -> Dict[str, Any]:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(p: Path, d: Dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.name + ".")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(d, fh, ensure_ascii=False)
    os.replace(tmp, p)


def bot_ids() -> Dict[str, str]:
    """llm → Discord 사용자 id (mention.ts 가 로그인 때 적는다)."""
    return {k: str(v) for k, v in _read(_ids_path()).items() if k in LLMS and v}


def _locked(fn: Callable[[], Any]) -> Any:
    """세 봇이 동시에 로그인·멘션돼 같은 파일을 고친다 — 읽고 쓰는 동안 잠근다(실측: 잠금 없이 하나가 사라졌다)."""
    import fcntl
    lp = ms.marina_home() / "mention.lock"
    lp.parent.mkdir(parents=True, exist_ok=True)
    with open(lp, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            return fn()
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def save_bot_id(llm: str, uid: str) -> None:
    def go() -> None:
        d = _read(_ids_path())
        d[llm] = uid
        _write(_ids_path(), d)
    _locked(go)


# ── 어디서 불렸나 ──────────────────────────────────────────────────────────

def target(channel: str, parent: str, category: str) -> Optional[Tuple[str, Path]]:
    """(프로젝트, 읽을 폴더). 방 채널이면 그 방 워크트리, 아니면 카테고리의 프로젝트 루트. 모르면 None.
    채팅·비서 방은 빈 폴더 — 거기선 디스크를 못 본다(형 2026-12-03, handle 이 디스크 금지로 돌린다)."""
    for rec in ms.load_sessions():
        chans = {str(rec.get("channelId") or "")} | set(ms.room_chans(rec))
        if channel in chans or (parent and parent in chans):
            proj = str(rec.get("project") or "")
            if not proj:
                return None
            if ms.is_chat_project(proj):
                return (proj, chat_sandbox())
            root = Path(str(rec.get("root") or ""))
            return (proj, root) if root.is_dir() else None
    for proj, pc in (_cfg().get("projects") or {}).items():
        if isinstance(pc, dict) and category and str(pc.get("categoryId") or "") == category:
            if ms.is_chat_project(proj):
                return (proj, chat_sandbox())
            try:
                root = ms.project_root(proj)
            except ms.SessionError:
                return None
            return (proj, root) if root.is_dir() else None
    return None


def chat_sandbox() -> Path:
    d = ms.marina_home() / "mention" / "chat-sandbox"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ── 핑퐁 예산 ──────────────────────────────────────────────────────────────

def budget(thread: str, from_bot: bool, now: Optional[float] = None) -> str:
    """'go' | 'ask'(상한 — 계속할까? 한 번) | 'stop'(이미 물었다). 사람 글이면 리셋."""
    return _locked(lambda: _budget(thread, from_bot, now))


def _budget(thread: str, from_bot: bool, now: Optional[float]) -> str:
    st = _read(_state_path())
    hops = st.setdefault("hops", {})
    cur = hops.get(thread) or {}
    if not from_bot:
        hops[thread] = {"n": 0, "asked": False, "at": now or time.time()}
        _write(_state_path(), st)
        return "go"
    n = int(cur.get("n") or 0)
    if n >= HOP_LIMIT:
        if cur.get("asked"):
            return "stop"
        hops[thread] = dict(cur, asked=True)
        _write(_state_path(), st)
        return "ask"
    hops[thread] = dict(cur, n=n + 1, at=now or time.time())
    _write(_state_path(), st)
    return "go"


def conv_get(llm: str, thread: str) -> str:
    return str((_read(_state_path()).get("convs") or {}).get(f"{llm}:{thread}") or "")


def conv_set(llm: str, thread: str, cid: str, force: bool = False) -> None:
    if not cid and not force:
        return
    def go() -> None:
        st = _read(_state_path())
        convs = st.setdefault("convs", {})
        if cid:
            convs[f"{llm}:{thread}"] = cid
        else:
            convs.pop(f"{llm}:{thread}", None)
        _write(_state_path(), st)
    _locked(go)


MAX_RUNS = 3          # 맥 전체 동시 실행 상한(세션 스무 개가 같이 쓰는 맥, 리뷰 I7)


class _run_slot:
    """같은 스레드×봇은 한 번에 하나(같은 대화를 동시에 이어 쓰지 않게, 리뷰 I6) + 전체 MAX_RUNS 개."""
    def __init__(self, llm: str, thread: str):
        self.llm, self.thread = llm, thread
        self.fhs: List[Any] = []

    def __enter__(self) -> "_run_slot":
        import fcntl
        d = ms.marina_home() / "mention" / "locks"
        d.mkdir(parents=True, exist_ok=True)
        conv = open(d / f"{self.llm}-{self.thread}.lock", "a")
        fcntl.flock(conv, fcntl.LOCK_EX)
        self.fhs.append(conv)
        while True:
            for i in range(MAX_RUNS):
                fh = open(d / f"slot-{i}.lock", "a")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.fhs.append(fh)
                    return self
                except OSError:
                    fh.close()
            time.sleep(2)

    def __exit__(self, *exc: Any) -> None:
        for fh in self.fhs:
            fh.close()          # 닫으면 잠금이 풀린다


# ── 프롬프트 ───────────────────────────────────────────────────────────────

def _who(m: Dict[str, Any], ids: Dict[str, str]) -> str:
    a = m.get("author") or {}
    rev = {v: k for k, v in ids.items()}
    if str(a.get("id")) in rev:
        return "@" + NAMES[rev[str(a.get("id"))]]
    return str(a.get("global_name") or a.get("username") or "?")


def _plain(text: str, ids: Dict[str, str]) -> str:
    for llm, uid in ids.items():
        text = text.replace(f"<@{uid}>", "@" + NAMES[llm]).replace(f"<@!{uid}>", "@" + NAMES[llm])
    return text


IMAGE_TOOL = Path.home() / "IdeaProjects/sumin/shared/bin/gemini-image"


def outbox_rule(llm: str, out: Optional[Path]) -> str:
    """그림·파일 = 보낼 파일함(out)에만. 거기 생긴 파일은 답에 첨부된다. 레포는 여전히 못 쓴다(형 2026-12-03)."""
    if out is None:
        return ""
    if llm == "gemini":
        return (f"그림이 필요하면 셸로 `{IMAGE_TOOL} {out}/<이름>.png \"<그림 설명>\"` 를 실행한다(1분쯤) — "
                f"{out} 안에 생긴 파일은 답에 첨부된다. 그 밖의 곳엔 쓰지 않는다.\n")
    return "그림이 필요하면 @제미나이 에게 부탁한다(그 봇이 그려 첨부한다).\n"


def build_prompt(llm: str, project: str, root: Path, history: List[Dict[str, Any]], msg: Dict[str, Any],
                 ids: Dict[str, str], out: Optional[Path] = None) -> str:
    others = ", ".join(f"@{NAMES[k]} = <@{v}>" for k, v in sorted(ids.items()) if k != llm) or "없음"
    lines = [f"[{_who(m, ids)}] {_plain(str(m.get('content') or ''), ids)}" for m in history if m.get("content")]
    if ms.is_chat_project(project):        # 채팅·비서 방 — 디스크는 못 본다(도구도 그렇게 막혀 있다)
        head = (f"너는 Discord 대화방에서 @{NAMES[llm]} 로 멘션돼 불렸다.\n"
                "규칙: 이 컴퓨터의 디스크·파일은 볼 수 없다 — 대화·웹 검색으로만 답한다. 파일·폴더·계정 정보를 묻는 요청은 정중히 거절한다.\n")
    else:
        head = (f"너는 Discord 스레드에서 @{NAMES[llm]} 로 멘션돼 불렸다. 프로젝트 {project}, 작업 폴더 {root}.\n"
                "규칙: 레포는 읽기 전용이다 — 파일 수정·커밋·배포·설치를 하지 않는다(조사·리뷰·의견만). 수정이 필요하면 무엇을 고칠지 말로 제안한다.\n")
    return (
        head
        + outbox_rule(llm, out) +
        f"다른 봇에게 넘기거나 검증을 부탁할 땐 그 봇 멘션을 **글 맨 앞에** 적는다(가운데 멘션은 그 봇이 안 받는다): {others}. 필요 없으면 멘션하지 않는다.\n"
        "답은 한국어, 결론부터, 짧게(Discord 한 메시지 1900자 안쪽).\n\n"
        + ("## 스레드 지난 글\n" + "\n".join(lines[-HISTORY:]) + "\n\n" if lines else "")
        + f"## 지금 너를 부른 글\n[{_who(msg, ids)}] {_plain(str(msg.get('content') or ''), ids)}\n"
    )


# ── 실행(읽기 전용) ────────────────────────────────────────────────────────

def _env() -> Dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + str(Path.home() / ".local/bin") + ":" + env.get("PATH", "/usr/bin:/bin")
    for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "DISCORD_BOT_TOKEN", "MARINA_MENTION_TOKENS",
              "MARINA_AGY_HOOK_LOGONLY", "MARINA_AGY_HOOK_LOG"):       # 기록 전용 모드가 새면 훅이 다 허용한다(리뷰 C3)
        env.pop(k, None)
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"
    return env


# 읽기 전용 밖 경로(샌드박스 밖에서 도는 플러그인·앱·화면/브라우저 조작·하위 에이전트·사용자 훅·그림 생성)는 끈다(리뷰 C2)
CODEX_OFF = ("plugins", "apps", "computer_use", "browser_use", "browser_use_external", "multi_agent", "hooks",
             "image_generation", "code_mode_host", "multi_agent_v2")
CODEX_NOREAD_OFF = ("shell_tool", "unified_exec", "view_image")     # 채팅·비서 방: 파일·그림 파일도 못 읽게


def codex_mcp_names() -> List[str]:
    """코덱스 설정의 MCP 서버 이름들 — 멘션 실행에선 하나씩 enabled=false 로 끈다(mcp_servers={} 는 안 먹음, 실측 2026-12-03).
    끄지 않으면 aside(형 브라우저)·computer-use 가 샌드박스 밖에서 돈다(리뷰 C2)."""
    try:
        import marina_codex
        home = marina_codex.codex_home(marina_codex.codex_cfg(_cfg())["account"])
        text = (Path(home) / "config.toml").read_text(encoding="utf-8")
    except Exception:
        return []
    return sorted(set(re.findall(r"(?m)^\[mcp_servers\.([A-Za-z0-9_-]+)\]", text)))


def argv_for(llm: str, root: Path, prompt: str, conv: str, out_file: str = "", noread: bool = False) -> List[str]:
    """noread = 채팅·비서 방: 디스크를 못 읽게(claude 웹 도구만, codex 셸 끔, agy 는 훅이 MARINA_AGY_NOREAD 로)."""
    if llm == "claude":
        # 사용자 플러그인·훅·MCP 를 싣지 않는다(읽기 전용 밖 쓰기 경로 — suggest_slug 선례, 리뷰 I4).
        # 작업 폴더는 --add-dir 로만 준다 — cwd 를 워크트리로 두면 방의 --continue 가 이 대화를 이어 버린다(리뷰 C1)
        a = ["claude", "-p", "--output-format", "json", "--permission-mode", "dontAsk", "--strict-mcp-config",
             "--setting-sources", "", "--add-dir", str(root)]
        tools = "WebSearch,WebFetch" if noread else "Read,Grep,Glob,WebSearch,WebFetch"
        a += ["--tools", tools, "--allowedTools", tools]
        a += ["--resume", conv] if conv else []
        return a + ["--", prompt]
    if llm == "codex":
        # resume 은 -C·--sandbox 를 안 받는다 — 둘 다 cwd(subprocess)·-c sandbox_mode 로 맞춘다
        return ["codex", "exec"] + (["resume", conv] if conv else []) + [
            "--json", "-o", out_file, "--skip-git-repo-check", "-c", "check_for_update_on_startup=false",
            "-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"'] + [
            x for n in codex_mcp_names() for x in ("-c", f"mcp_servers.{n}.enabled=false")] + [
            x for f in CODEX_OFF + (CODEX_NOREAD_OFF if noread else ()) for x in ("--disable", f)] + [prompt]
    a = ["agy", "-p", prompt, "--output-format", "json", "--print-timeout", f"{RUN_TIMEOUT - 30}s", "--add-dir", str(root)]
    return a + (["--conversation", conv] if conv else [])


AGY_HOOKS = Path.home() / ".gemini/config/hooks.json"


def agy_guarded() -> bool:
    """agy 읽기 전용은 전역 훅(agy-readonly-hook)이 지킨다 — 등록이 없으면(팀원 맥 등) 제미나이를 안 돌린다(리뷰 C3)."""
    try:
        return "agy-readonly-hook" in AGY_HOOKS.read_text(encoding="utf-8")
    except OSError:
        return False


def workdir(llm: str, thread: str) -> Path:
    """CLI 를 돌리는 전용 폴더 — 방 워크트리가 아니다(대화 기록이 방의 --continue·sid 찾기에 섞이지 않게, 리뷰 C1)."""
    d = ms.marina_home() / "mention" / f"{llm}-{thread}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def parse_output(llm: str, out: str, out_file_text: str = "") -> Tuple[str, str]:
    """(답, 대화 id)."""
    if llm == "codex":
        cid = ""
        for line in out.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "thread.started":
                cid = str(ev.get("thread_id") or "")
        return out_file_text.strip(), cid
    try:
        d = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
    except ValueError:
        return out.strip(), ""
    if llm == "claude":
        return str(d.get("result") or "").strip(), str(d.get("session_id") or "")
    return str(d.get("response") or "").strip(), str(d.get("conversation_id") or "")


FAILED = "⚠️ 답을 못 만들었어"


def run_llm(llm: str, root: Path, prompt: str, conv: str) -> Tuple[str, str]:
    """(답, 대화 id). 실패하면 답이 FAILED 로 시작하고 원문은 로그에만(채널에 경로·계정이 새지 않게, 리뷰 I10)."""
    env = _env()
    noread = os.environ.get("MARINA_MENTION_NOREAD") == "1"
    out_file = ""
    cwd = Path(os.environ.get("MARINA_MENTION_WORK") or tempfile.mkdtemp(prefix="mention-work."))
    if llm == "codex":
        import marina_codex
        env["CODEX_HOME"] = str(marina_codex.codex_home(marina_codex.codex_cfg(_cfg())["account"]))
        fd, out_file = tempfile.mkstemp(prefix="mention-codex.", suffix=".txt")
        os.close(fd)
    if llm == "gemini":
        if not agy_guarded():
            return f"{FAILED} — 이 맥엔 제미나이 읽기 전용 훅이 없어(~/.gemini/config/hooks.json).", ""
        env["MARINA_AGY_READONLY"] = "1"
        if noread:
            env["MARINA_AGY_NOREAD"] = "1"
    p = None
    try:
        # 새 세션으로 띄워 시간 초과 때 손자(셸·MCP)까지 같이 끝낸다(리뷰 S5)
        p = subprocess.Popen(argv_for(llm, root, prompt, conv, out_file, noread), cwd=str(cwd), env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, start_new_session=True)
        stdout, stderr = p.communicate(timeout=RUN_TIMEOUT)
        text = Path(out_file).read_text(encoding="utf-8") if out_file and Path(out_file).exists() else ""
        ans, cid = parse_output(llm, stdout or "", text)
        if not ans:
            _log(f"run {llm} rc={p.returncode} conv={conv}: " + " / ".join(((stderr or "") + (stdout or "")).strip().splitlines()[-4:]))
            return f"{FAILED}(종료 코드 {p.returncode}). 자세한 건 마리나 로그(mention.log).", ""
        return ans, cid
    except subprocess.TimeoutExpired:
        import signal
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            pass
        return f"{FAILED} — {RUN_TIMEOUT // 60}분 안에 못 끝냈어.", ""
    except OSError as exc:
        _log(f"run {llm} spawn failed: {exc}")
        return f"{FAILED} — {NAMES[llm]} CLI 를 못 띄웠어.", ""
    finally:
        if out_file:
            try:
                os.unlink(out_file)
            except OSError:
                pass


# ── 게시 ───────────────────────────────────────────────────────────────────

def chunks(text: str, size: int = MSG_MAX) -> List[str]:
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > size:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:size])
            line = line[size:]
        if len(cur) + len(line) > size:
            out.append(cur)
            cur = ""
        cur += line
    if cur.strip():
        out.append(cur)
    return out or ["(빈 답)"]


def ensure_thread(dc: "ms.Discord", ch: Dict[str, Any], msg_id: str, title: str) -> str:
    """스레드 안이면 그대로, 채널 글이면 그 글에서 스레드를 연다(이미 열렸으면 그 스레드)."""
    if int(ch.get("type") or 0) in (10, 11, 12):
        return str(ch["id"])
    try:
        th = dc._req("POST", f"/channels/{ch['id']}/messages/{msg_id}/threads",
                     {"name": (title.strip() or "멘션")[:90], "auto_archive_duration": 1440})
        return str(th["id"])
    except ms.DiscordError as exc:
        # 400 중 160004(이미 스레드가 있는 글)만 — 스레드 id = 글 id. 다른 400 은 실패로(리뷰 I8)
        if exc.code == 400 and _has_thread(dc, ch, msg_id):
            return msg_id
        raise


def _has_thread(dc: "ms.Discord", ch: Dict[str, Any], msg_id: str) -> bool:
    """DiscordError 는 본문 코드를 안 들고 와서 직접 확인한다 — 글 id 가 곧 스레드 id 인 채널이 있는가."""
    try:
        th = dc._req("GET", f"/channels/{msg_id}")
        return str(th.get("parent_id") or "") == str(ch.get("id"))
    except ms.SessionError:
        return False


_LEAD = re.compile(r"\s*<@!?(\w+)>")


def leading(text: str, ids: Optional[Dict[str, str]] = None) -> List[str]:
    """글 맨 앞에 붙은 멘션 묶음 중 멘션 봇들 — 이들이 이 글을 받는다(형 2026-12-03).
    가운데 멘션('고치고 @코덱스 리뷰')은 방이 받는다 — 방이 끝내고 봇을 맨 앞에 불러 넘긴다."""
    ids = bot_ids() if ids is None else ids
    rev = {v: k for k, v in ids.items()}
    got, pos = [], 0
    while True:
        m = _LEAD.match(text or "", pos)
        if not m:
            return got
        if m.group(1) in rev and rev[m.group(1)] not in got:
            got.append(rev[m.group(1)])
        pos = m.end()


def marina_bot_id() -> str:
    """방 세션들이 글을 쓰는 마리나 봇 id — 방이 일 끝내고 멘션 봇을 부를 수 있게 허용한다."""
    try:
        return ms.Discord(ms.read_token(_cfg())).me()
    except ms.SessionError:
        return ""


def allowed(author: Dict[str, Any], project: str, ids: Dict[str, str], marina: str = "") -> bool:
    """사람은 그 프로젝트 허용 목록(discord.json projects.<p>.allow)에 있어야, 봇은 멘션 봇·마리나 봇만(리뷰 C2).
    허용 목록이 비면 아무도 안 된다 — 멘션 봇은 디스크를 읽을 수 있어 '채널 보는 모두'로 열지 않는다."""
    uid = str(author.get("id") or "")
    if author.get("bot"):
        return uid in ids.values() or (bool(marina) and uid == marina)
    if ms.is_chat_project(project):
        return bool(uid)          # 채팅·비서 방은 역할로 닫혀 있고 봇은 디스크를 못 본다 — 방에 있는 사람 누구나
    pc = (_cfg().get("projects") or {}).get(project) or {}
    return uid in [str(a) for a in (pc.get("allow") or [])] if isinstance(pc, dict) else False


def handle(llm: str, channel: str, message: str, run: Optional[Callable[..., Tuple[str, str]]] = None) -> str:
    tokens = available()
    if llm not in tokens:
        return "skip:no-token"
    dc = ms.Discord(tokens[llm])
    ids = bot_ids()
    msg = dc._req("GET", f"/channels/{channel}/messages/{message}")
    author = msg.get("author") or {}
    if str(author.get("id")) == ids.get(llm):
        return "skip:self"
    if llm not in leading(str(msg.get("content") or ""), ids):
        return "skip:not-leading"        # 글 가운데 멘션은 방이 받는다
    ch = dc._req("GET", f"/channels/{channel}")
    parent = str(ch.get("parent_id") or "") if int(ch.get("type") or 0) in (10, 11, 12) else ""
    category = str(ch.get("parent_id") or "")
    if parent:
        try:
            category = str(dc._req("GET", f"/channels/{parent}").get("parent_id") or "")
        except ms.SessionError:
            category = ""
    where = target(channel, parent, category)
    if where is None:
        return "skip:not-dev"
    project, root = where
    marina = marina_bot_id()
    if not allowed(author, project, ids, marina):
        return "skip:not-allowed"
    thread = ensure_thread(dc, ch, message, _plain(str(msg.get("content") or ""), ids))
    verdict = budget(thread, bool(author.get("bot")))
    if verdict == "stop":
        return "skip:budget"
    if verdict == "ask":
        dc._req("POST", f"/channels/{thread}/messages",
                {"content": f"봇끼리 {HOP_LIMIT}번 주고받았어. {CONTINUE} 이어 가려면 봇을 다시 멘션해 줘."})
        return "ask"
    history = []
    if thread != channel or int(ch.get("type") or 0) in (10, 11, 12):
        try:
            got = dc._req("GET", f"/channels/{thread}/messages?limit={HISTORY + 1}")
            # 허용 안 된 사람 글은 프롬프트에 안 넣는다(주입 방지, 리뷰 C2)
            history = [m for m in reversed(got if isinstance(got, list) else [])
                       if str(m.get("id")) != message and allowed(m.get("author") or {}, project, ids, marina)]
        except ms.SessionError:
            history = []
    try:
        dc._req("POST", f"/channels/{thread}/typing")
    except ms.SessionError:
        pass
    out = Path(tempfile.mkdtemp(prefix="mention-out."))
    os.environ["MARINA_MENTION_OUT"] = str(out)          # agy 훅·gemini-image 가 이 폴더 쓰기만 허용한다
    os.environ["MARINA_MENTION_WORK"] = str(workdir(llm, thread))
    os.environ["MARINA_MENTION_NOREAD"] = "1" if ms.is_chat_project(project) else ""
    try:
        prompt = build_prompt(llm, project, root, history, msg, ids, out)
        with _run_slot(llm, thread):
            conv = conv_get(llm, thread)
            ans, cid = (run or run_llm)(llm, root, prompt, conv)
            if conv and ans.startswith(FAILED):        # 이어 쓰던 대화가 깨졌으면 새 대화로 한 번 더(리뷰 I5)
                conv_set(llm, thread, "", force=True)
                ans, cid = (run or run_llm)(llm, root, prompt, "")
        conv_set(llm, thread, cid)
        files = sorted(f for f in out.iterdir() if f.is_file() and 0 < f.stat().st_size <= 24 << 20)[:10]
        parts = chunks(ans)
        for i, part in enumerate(parts):
            if files and i == len(parts) - 1:      # 첨부는 마지막 조각에
                import marina_share
                marina_share.upload_message(dc.base, tokens[llm], thread, part, files,
                                            mention_users=list(ids.values()))
            else:
                dc._req("POST", f"/channels/{thread}/messages",
                        {"content": part, "allowed_mentions": {"parse": [], "users": list(ids.values())}})
    finally:
        import shutil
        shutil.rmtree(str(out), ignore_errors=True)
    return "ok"


# ── 제미나이 작업 방(형 2026-12-04) ─────────────────────────────────────────
# tmux 세션 없이, 방 채널의 글마다 @제미나이 봇이 워크트리에서 agy 를 한 번 돌려(쓰기 가능) 답한다.
# 같은 방은 한 번에 하나(채널 잠금) — 일하는 동안 온 글은 차례로 이어 받는다. 멘션 실행 슬롯(MAX_RUNS)은 안 쓴다(한 시간 잡을 수 있어서).

ROOM_TIMEOUT = 3600
ROOM_TYPING_S = 8


def post_as(llm: str, channel: str, text: str, reply_to: str = "") -> None:
    tok = available().get(llm)
    if not tok:
        raise ms.SessionError(f"{llm} 봇 토큰 없음")
    dc = ms.Discord(tok)
    for i, part in enumerate(chunks(text) or [""]):
        body: Dict[str, Any] = {"content": part, "allowed_mentions": {"parse": []}}
        if reply_to and i == 0:
            body["message_reference"] = {"message_id": reply_to, "fail_if_not_exists": False}
        dc._req("POST", f"/channels/{channel}/messages", body)


def room_of(channel: str) -> Optional[Dict[str, Any]]:
    return next((s for s in ms.load_sessions() if ms.is_gemini(s) and str(s.get("channelId")) == str(channel)), None)


def room_prompt(rec: Dict[str, Any], msg: Dict[str, Any], ids: Dict[str, str], out: Path) -> str:
    atts = [str(a.get("url") or "") for a in (msg.get("attachments") or []) if a.get("url")]
    return (
        f"너는 Discord '제미나이 작업 방'의 개발자다. 프로젝트 {rec.get('project')}, 작업 폴더(git 워크트리) {rec.get('root')}. "
        "이 방의 글은 형(주인)이 너에게 직접 시키는 일이다.\n"
        "규칙:\n"
        "- 레포의 AGENTS.md(없으면 CLAUDE.md·GEMINI.md)를 먼저 따른다. 파일 수정·테스트 실행은 해도 된다.\n"
        "- 커밋은 형이 시킬 때만. push·배포·운영 DB 쓰기·결제·계정 생성은 하지 않는다. 클라우드는 `~/IdeaProjects/sumin/shared/bin/cloud` 로만.\n"
        "- dev 서버는 marina 로만(`marina start <서비스>`), 다 쓰면 내린다. rm 에 맨 변수·글롭을 쓰지 않는다.\n"
        "- 형의 지시·결정은 받자마자 작업 폴더 `docs/handoff/owner-decisions.md` 에 한 줄(날짜·원문·상태)로 적고, 끝 보고 전에 그 목록과 대조한다.\n"
        f"- 형에게 보일 그림·파일은 {out} 에 두면 답에 첨부된다. 그림이 필요하면 `{IMAGE_TOOL} {out}/<이름>.png \"<설명>\"`.\n"
        "- 답은 한국어로 짧게: 첫 줄 결론, 형이 정할 게 있으면 다음 줄, 본문 3~5줄 불릿. 확인 안 한 건 했다고 쓰지 않는다.\n\n"
        f"## 형의 글\n[{_who(msg, ids)}] {_plain(str(msg.get('content') or ''), ids)}\n"
        + ("첨부: " + " ".join(atts) + "\n" if atts else "")
    )


def room_argv(prompt: str, conv: str) -> List[str]:
    a = ["agy", "-p", prompt, "--output-format", "json", "--dangerously-skip-permissions",
         "--print-timeout", f"{ROOM_TIMEOUT - 30}s"]
    return a + (["--conversation", conv] if conv else [])


def run_room(root: Path, prompt: str, conv: str) -> Tuple[str, str]:
    env = _env()
    for k in ("MARINA_AGY_READONLY", "MARINA_AGY_NOREAD", "MARINA_AGY_IMAGEONLY"):
        env.pop(k, None)
    p = None
    try:
        p = subprocess.Popen(room_argv(prompt, conv), cwd=str(root), env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, start_new_session=True)
        stdout, stderr = p.communicate(timeout=ROOM_TIMEOUT)
        ans, cid = parse_output("gemini", stdout or "")
        if not ans:
            _log(f"room rc={p.returncode} conv={conv}: " + " / ".join(((stderr or "") + (stdout or "")).strip().splitlines()[-4:]))
            return f"{FAILED}(종료 코드 {p.returncode}). 자세한 건 마리나 로그(mention.log).", ""
        return ans, cid
    except subprocess.TimeoutExpired:
        import signal
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (OSError, AttributeError):
            pass
        return f"{FAILED} — {ROOM_TIMEOUT // 60}분 안에 못 끝냈어. 더 작게 나눠 시켜 줘.", ""
    except OSError as exc:
        _log(f"room spawn failed: {exc}")
        return f"{FAILED} — agy 를 못 띄웠어.", ""


class _room_lock:
    def __init__(self, channel: str):
        self.channel, self.fh = channel, None

    def __enter__(self) -> "_room_lock":
        import fcntl
        d = ms.marina_home() / "mention" / "locks"
        d.mkdir(parents=True, exist_ok=True)
        self.fh = open(d / f"room-{self.channel}.lock", "a")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.fh:
            self.fh.close()


def handle_room(channel: str, message: str, run: Optional[Callable[..., Tuple[str, str]]] = None) -> str:
    rec = room_of(channel)
    if rec is None:
        return "skip:not-room"
    tokens = available()
    if "gemini" not in tokens:
        return "skip:no-token"
    dc = ms.Discord(tokens["gemini"])
    ids = bot_ids()
    msg = dc._req("GET", f"/channels/{channel}/messages/{message}")
    author = msg.get("author") or {}
    if str(author.get("id")) == ids.get("gemini"):
        return "skip:self"
    if int(msg.get("type") or 0) not in (0, 19):
        return "skip:system"               # 고정·스레드 생성 같은 시스템 글(글쓴이가 형이어도 지시가 아니다, 리뷰 I3)
    if not str(msg.get("content") or "").strip() and not msg.get("attachments"):
        return "skip:empty"
    lead = leading(str(msg.get("content") or ""), ids)
    if lead and "gemini" not in lead:
        return "skip:other-bot"            # 다른 봇을 맨 앞에 부른 글은 그 봇 몫
    project, root = str(rec.get("project") or ""), Path(str(rec.get("root") or ""))
    if not root.is_dir():
        return "skip:no-root"
    # 쓰기 가능한 실행이라 사람만, 그 프로젝트 허용 목록에 있는 사람만 — 봇·웹훅 글은 받지 않는다(리뷰 I4)
    if author.get("bot") or msg.get("webhook_id") or ms.is_chat_project(project) or not allowed(author, project, ids):
        return "skip:not-allowed"
    import threading
    stop = threading.Event()

    def typing() -> None:
        while not stop.is_set():
            try:
                dc._req("POST", f"/channels/{channel}/typing")
            except ms.SessionError:
                pass
            stop.wait(ROOM_TYPING_S)
    out = Path(tempfile.mkdtemp(prefix="gemini-room-out."))
    try:
        with _room_lock(channel):
            threading.Thread(target=typing, daemon=True).start()
            prompt = room_prompt(rec, msg, ids, out)
            key = f"room-{channel}"
            conv = conv_get("gemini", key)
            # 실패해도 다시 돌리지 않는다 — 쓰기 실행이 일부 하다 죽었을 수 있다(같은 지시 두 번 = 수정·커밋 겹침, 리뷰 I2)
            ans, cid = (run or run_room)(root, prompt, conv)
            conv_set("gemini", key, cid)
        stop.set()
        files = sorted(f for f in out.iterdir() if f.is_file() and 0 < f.stat().st_size <= 24 << 20)[:10]
        parts = chunks(ans)
        for i, part in enumerate(parts):
            if files and i == len(parts) - 1:
                import marina_share
                marina_share.upload_message(dc.base, tokens["gemini"], channel, part, files,
                                            reply_to=message if i == 0 else "", mention_users=list(ids.values()))
            else:
                body: Dict[str, Any] = {"content": part, "allowed_mentions": {"parse": [], "users": list(ids.values())}}
                if i == 0:
                    body["message_reference"] = {"message_id": message, "fail_if_not_exists": False}
                dc._req("POST", f"/channels/{channel}/messages", body)
    finally:
        stop.set()
        import shutil
        shutil.rmtree(str(out), ignore_errors=True)
    return "ok"


# ── 방 세션 gate ───────────────────────────────────────────────────────────

_CHANNEL_BODY = re.compile(r"<channel source=\\?\"plugin:discord:discord\\?\"[^>]*>(.*?)</channel>", re.S)


ALIVE_S = 180         # mention.ts 가 1분마다 남기는 숨 — 이보다 오래 없으면 듣는 봇이 없다고 본다


def listening() -> bool:
    try:
        return time.time() - (ms.marina_home() / "mention-alive").stat().st_mtime < ALIVE_S
    except OSError:
        return False


def gate(prompt: str) -> Optional[str]:
    """방 세션에 들어온 Discord 글이 **모두** 맨 앞에 멘션 봇을 부른 글이면 막을 이유, 아니면 None.
    듣는 봇이 떠 있지 않으면 막지 않는다 — 아무도 답 안 하는 글이 생기지 않게(리뷰 I1).
    깨우기는 놓친 글 여럿을 태그 여럿으로 묶는다 — 하나라도 일반 글이면 방이 받는다."""
    bodies = _CHANNEL_BODY.findall(prompt or "")
    if not bodies or not listening():
        return None
    ids = bot_ids()
    def called(body: str) -> List[str]:
        return leading(body.strip(), ids)
    if not all(called(b) for b in bodies):
        return None
    who = sorted({c for b in bodies for c in called(b)})
    return "멘션 봇(" + ", ".join("@" + NAMES[c] for c in who) + ")을 부른 글이라 이 방은 받지 않는다 — 그 봇이 스레드에 답한다"


def main(argv: List[str]) -> int:
    if argv[:1] == ["handle"] and len(argv) >= 7:
        a = dict(zip(argv[1::2], argv[2::2]))
        try:
            res = handle(a["--llm"], a["--channel"], a["--message"])
        except Exception as exc:          # 듣는 쪽(mention.ts)은 결과를 안 본다 — 로그 + 원글에 ⚠️(리뷰 I8)
            res = f"error:{type(exc).__name__}:{exc}"
            try:
                tok = available().get(a["--llm"])
                if tok:
                    ms.Discord(tok)._req("PUT", f"/channels/{a['--channel']}/messages/{a['--message']}/reactions/%E2%9A%A0%EF%B8%8F/@me")
            except Exception:
                pass
        _log(f"handle {a.get('--llm')} {a.get('--channel')}/{a.get('--message')} → {res}")
        return 0
    if argv[:1] == ["room"] and len(argv) >= 5:
        a = dict(zip(argv[1::2], argv[2::2]))
        try:
            res = handle_room(a["--channel"], a["--message"])
        except Exception as exc:
            res = f"error:{type(exc).__name__}:{exc}"
            try:
                tok = available().get("gemini")
                if tok:
                    ms.Discord(tok)._req("PUT", f"/channels/{a['--channel']}/messages/{a['--message']}/reactions/%E2%9A%A0%EF%B8%8F/@me")
            except Exception:
                pass
        _log(f"room {a.get('--channel')}/{a.get('--message')} → {res}")
        return 0
    if argv[:1] == ["save-id"] and len(argv) == 3:
        save_bot_id(argv[1], argv[2])
        return 0
    if argv[:1] == ["gate"]:
        try:
            payload = json.load(sys.stdin)
        except ValueError:
            return 0
        why = gate(str(payload.get("prompt") or ""))
        if why:
            print(json.dumps({"decision": "block", "reason": why}, ensure_ascii=False))
        return 0
    print("쓰는 법: marina_mention.py handle --llm L --channel C --message M | room --channel C --message M | save-id L ID | gate < 훅입력", file=sys.stderr)
    return 2


def _log(msg: str) -> None:
    p = ms.marina_home() / "mention.log"
    try:
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%m-%d %H:%M:%S ") + msg[:500] + "\n")
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
