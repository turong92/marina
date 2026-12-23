"""로컬 모델(젬마) 방 — 개발 방의 모델을 로컬 LLM 으로 고르면 올린 파일(inbox)만 다루는 가둔 claude 로 띄운다.
스펙: docs/handoff/2026-12-23-local-gemma-room-spec.md. 켜는 값은 ~/.marina/discord.json 의 localModels — 없으면 아무 일도 안 한다.

원래 대화(sessionId·forkedFrom)는 안 건드린다. 로컬 대화는 localSessionId, 지금 로컬로 도는지는 상태 폴더의 표식으로 가른다."""
from __future__ import annotations

import fcntl
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import marina_room_store as mst

MODELS = {"gemma": {"title": "젬마 (올린 파일만)", "server": "gemma-4-26b-a4b-it-abliterated", "context": 65536}}

PREFIX = "local-"               # 상태 폴더의 설정 파일 — 도는 로컬 세션이 클로드용 settings.json 재작성에 안 덮이게
_ACTIVE = "local-active"
_MAX_OUTPUT = 8192
_FILE_TOOLS = ["Read", "Edit", "Write", "Glob", "Grep"]
_ALLOW = _FILE_TOOLS + ["mcp__marina__reply"]     # progress 는 뺀다 — 디코가 안 붙으면 젬마가 끝없이 다시 부른다(실측 163회)
_UNUSED = ["AskUserQuestion"] + [f"mcp__marina__{t}" for t in (
    "open_chat", "list_chats", "make_image", "make_pdf", "take_attachment", "ask_terminal",
    "remind_at", "remind_list", "remind_cancel", "open_thread", "share_file")]


class TunnelError(mst.SessionError):
    pass


def settings() -> dict[str, dict[str, Any]]:
    """설정에 있고 우리가 아는 모델만. 설정이 없거나 못 읽으면 빈 것."""
    try:
        raw = mst.load_config().get("localModels")
    except (mst.SessionError, AttributeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if k in MODELS and isinstance(v, dict)}


def catalog_rows() -> list[dict[str, str]]:
    return [{"id": k, "title": MODELS[k]["title"]} for k in settings()]


def is_local(rec: dict[str, Any]) -> bool:
    """개발 방 + 로컬 모델. 설정을 지워도 참 — 그때는 띄우기가 실패한다(조용히 클로드 계정으로 가지 않게)."""
    return (not rec.get("kind") and str(rec.get("model") or "") in MODELS
            and str(rec.get("engine") or "claude") == "claude")


def active(rec: dict[str, Any]) -> bool:
    sdir = str(rec.get("stateDir") or "")
    return bool(sdir) and (Path(sdir) / _ACTIVE).is_file()


def involved(rec: dict[str, Any]) -> bool:
    """골랐거나 아직 로컬로 도는 방 — 세션을 갈아치우는 규칙(새 세션·계정 전환·유휴 손질)은 건너뛴다."""
    return is_local(rec) or active(rec)


def view(rec: dict[str, Any]) -> dict[str, Any]:
    """대화 기록을 찾는 쪽이 볼 기록 — 로컬로 도는 동안만 sessionId 가 로컬 대화."""
    if not active(rec) or not rec.get("localSessionId"):
        return rec
    return {**rec, "sessionId": rec["localSessionId"]}


def deactivate(rec: dict[str, Any]) -> None:
    sdir = str(rec.get("stateDir") or "")
    if sdir:
        (Path(sdir) / _ACTIVE).unlink(missing_ok=True)


def files_dir(rec: dict[str, Any]) -> Path:
    """로컬 모델의 작업 폴더(cwd·가둠·첨부 기준). 상태 폴더는 `.claude` 밑이라 그 안 쓰기는 claude 도 가드도 거절한다."""
    return mst.marina_home() / "local-files" / Path(str(rec.get("stateDir") or "")).name


def drop_dir(rec: dict[str, Any]) -> Path:
    """앱 첨부·긴 글 파일을 둘 곳 — 로컬 모델 방은 그 작업 폴더, 그 밖은 inbox."""
    return files_dir(rec) if involved(rec) else Path(str(rec.get("stateDir") or "")) / "inbox"


# 마리나가 만든 긴 글 파일 — 형이 올린 것이 아니다(올린 것은 modori-<id>-<이름>)
_LONG_TEXT = re.compile(r"(modori-\d+|discord-\d+|tag-.*|modori-q:.*|modori-[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})\.txt")


def _seed(sd: Path, folder: Path) -> None:
    """띄울 때마다 형이 올린 파일의 사본만 더한다. 있는 것은 덮지 않는다(젬마가 고친 것)."""
    for cur, _, files in os.walk(sd / "inbox"):
        for name in files:
            src = Path(cur) / name
            dest = folder / src.relative_to(sd / "inbox")
            if src.is_symlink() or not src.is_file() or _LONG_TEXT.fullmatch(name) or dest.exists() or dest.is_symlink():
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)


# ── 터널 ──
def _probe(url: str, server: str) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url + "/v1/models", timeout=5) as res:
            data = json.loads(res.read().decode("utf-8"))
        return any(m.get("id") == server for m in data.get("data") or [])
    except (OSError, ValueError, AttributeError, TypeError, http.client.HTTPException):
        return False


_LOCK_WAIT_S = 30.0       # 남이 여는 중이면 기다리는 상한
_OPEN_S = 50.0            # 잠금 뒤 여는 데 쓰는 상한 — 둘을 더해도 UserPromptSubmit 훅(90초) 안


def _ssh(args: list[str], limit: float = 25.0) -> subprocess.CompletedProcess:
    # -f 로 남는 ssh 가 출력 파이프를 물고 있으면 끝나지 않는다 — 터널을 여는 호출은 출력을 버린다
    quiet = "-f" in args
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", *args], text=True, timeout=max(1.0, min(25.0, limit)),
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL if quiet else subprocess.PIPE,
                          stderr=subprocess.DEVNULL if quiet else subprocess.PIPE)


def ensure_tunnel(model: str) -> str:
    """이 맥의 127.0.0.1 로 모델 서버를 잇고 주소를 돌려준다. 이미 답하면 그대로. 못 붙으면 TunnelError."""
    conf = settings().get(model)
    if conf is None:
        raise TunnelError(f"젬마 설정이 없어 — discord.json 의 localModels.{model} 을 확인해")
    host, box = str(conf.get("ssh") or ""), str(conf.get("container") or "")
    try:
        port = int(conf.get("port") or 0)
        local = int(conf.get("localPort") or port)
    except (TypeError, ValueError):
        port = local = 0
    if not (re.fullmatch(r"[A-Za-z0-9_.@-]+", host) and re.fullmatch(r"[A-Za-z0-9_.-]+", box)
            and not host.startswith("-") and not box.startswith("-") and port and local):
        raise TunnelError(f"젬마 설정이 이상해 — localModels.{model} 의 ssh·container·port 를 확인해")
    server = MODELS[model]["server"]
    url = f"http://127.0.0.1:{local}"
    if _probe(url, server):
        return url
    home = mst.marina_home()
    home.mkdir(parents=True, exist_ok=True)
    sock = f"/tmp/marina-lm-{os.getuid()}-{local}.sock"      # 유닉스 소켓 경로는 104자 제한
    with open(home / "local-tunnel.lock", "w") as lock:
        until = time.monotonic() + _LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= until:
                    raise TunnelError("젬마 터널을 다른 방이 아직 여는 중이야 — 잠시 뒤에 다시 해 줘")
                time.sleep(0.1)
        if _probe(url, server):
            return url
        end = time.monotonic() + _OPEN_S

        def ssh(args: list[str]) -> subprocess.CompletedProcess:
            return _ssh(args, end - time.monotonic())
        try:
            ssh(["-S", sock, "-O", "exit", host])             # 내가 연 옛 터널만(소켓으로 가린다)
            Path(sock).unlink(missing_ok=True)                # 남은 파일이 있으면 -M 이 새 소켓을 못 만든다
            got = ssh([host, "docker inspect " + box + " --format "
                       "'{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}'"])
            ips = (got.stdout or "").split()
            if got.returncode == 0 and ips and re.fullmatch(r"(\d{1,3}\.){3}\d{1,3}", ips[0]):
                opened = ssh(["-f", "-M", "-S", sock, "-N", "-o", "ExitOnForwardFailure=yes",
                              "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
                              "-L", f"127.0.0.1:{local}:{ips[0]}:{port}", host])
                for _ in range(10 if opened.returncode == 0 else 0):
                    if _probe(url, server):
                        return url
                    if time.monotonic() >= end:
                        break
                    time.sleep(0.5)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"[marina] 젬마 터널: {exc!r}")
    raise TunnelError("젬마 서버에 못 붙었어 — 사무실 피시와 ssh 연결을 확인해")


# ── 전용 클로드 홈 ──
def home_dir() -> Path:
    return mst.marina_home() / "local-claude"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _prepare_home(cwd: Path) -> Path:
    """계정 로그인도 플러그인도 없는 클로드 설정 폴더. 대화 기록만 평소 자리(projects 링크)."""
    d = home_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    projects = Path(os.environ.get("MARINA_CLAUDE_PROJECTS") or "~/.claude/projects").expanduser()
    projects.mkdir(parents=True, exist_ok=True)
    link = d / "projects"
    if not link.is_symlink():
        if link.exists():       # 진짜 폴더 — 안의 기록은 지우지 않는다
            raise mst.SessionError(f"젬마 전용 홈의 projects 가 링크가 아니야 — 옮기거나 확인해: {link}")
        os.symlink(str(projects), str(link))
    elif os.readlink(str(link)) != str(projects):
        link.unlink()
        os.symlink(str(projects), str(link))
    mine = _read_json(d / ".claude.json")
    mine.update({"hasCompletedOnboarding": True, "theme": mine.get("theme") or "dark"})
    mine.setdefault("projects", {}).setdefault(os.path.realpath(str(cwd)), {})["hasTrustDialogAccepted"] = True
    mst._write_json(d / ".claude.json", mine)
    return d


# ── 띄우기 ──
def _rules(rec: dict[str, Any], folder: Path) -> str:
    import marina_room_rules as mru
    import marina_media_pipeline as mmp
    pipeline = ("\n- 이 방은 media_pipeline 고정 작업 도구로만 미디어 서버를 쓸 수 있다. 토큰·명령·임의 주소는 받지 않는다. "
                "먼저 usage를 확인하고 생성은 미리보기부터 한다. 도구의 실제 응답을 본 범위만 성공이라고 말한다. "
                "도구를 부르지 않았으면 연결·완료라고 말하지 않는다. POLICY_REJECTED면 멈추고 사람에게 알린다. "
                "쓰기는 request_key를 정하고 같은 요청 재시도에 같은 키를 쓴다. 결과는 방 안에 download한 뒤 reply에 첨부한다."
                if mmp.enabled(rec) else "")
    access = ("명령 실행·다른 폴더·일반 인터넷은 안 된다. media_pipeline 고정 도구만 예외다." if pipeline else
              "명령 실행·인터넷·다른 폴더는 안 된다 — 그런 부탁에는 못 한다고 답한다.")
    return (
        "이 세션은 Discord 채널에 연결돼 있다. 상대는 Discord 만 보고 이 터미널은 보지 않는다.\n"
        "- 답은 반드시 marina MCP 의 reply 도구(mcp__marina__reply)로 한국어로 보낸다. "
        f"chat_id 는 숫자 채널 ID {rec.get('channelId')}만 쓴다(방 이름은 안 된다). reply_to 는 받은 글의 message_id(있으면).\n"
        f"- 너는 이 폴더({folder}) 안의 파일만 읽고 고칠 수 있다. {access}\n"
        "- Discord 에 붙인 첨부는 여기서 받을 수 없다 — 받은 글에 첨부가 있으면 \"파일은 앱에서 올려 줘\"라고 답한다.\n"
        "- 파일을 고치거나 만들었으면 reply 의 files 에 그 절대 경로를 넣어 첨부한다." + pipeline
    )


def _write_settings(rec: dict[str, Any], sdir: Path) -> None:
    import marina_engine_claude as mec
    import marina_session as ms
    # on=True: 답은 마리나 reply 뿐이라 첨부 가드·답 훅이 그 도구에 걸려야 한다. only=True: 파일 도구도 작업 폴더 안만
    path = mec.write_settings(sdir, chat_root=files_dir(rec), prefix=PREFIX, on=True, only=True)
    data = json.loads(path.read_text(encoding="utf-8"))
    data.pop("enabledPlugins", None)
    data["permissions"]["allow"] = list(_ALLOW)
    import marina_media_pipeline as mmp
    if mmp.enabled(rec):
        data["permissions"]["allow"].append("mcp__marina__media_pipeline")
    hook = shlex.join(ms._hook_entry(fast=True) + ["hook-local-tunnel"]) + " || true"
    data["hooks"]["UserPromptSubmit"][0]["hooks"].insert(0, {"type": "command", "command": hook, "timeout": 90})
    mst._write_json(path, data)


def launch(rec: dict[str, Any], resume: bool = False, first: str = "") -> tuple[Path, list[str]]:
    """(작업 폴더, 인자). 터널·설정·전용 홈을 먼저 갖춘다 — 하나라도 안 되면 SessionError 로 안 띄운다."""
    import marina_discord_renew as mdr
    import marina_engine_claude_transcript as mect
    import marina_journal as mj
    model = str(rec["model"])
    if not mj.enabled(str(rec.get("channelId") or "")):      # 플러그인이 없어 마리나 reply 가 유일한 답 길
        raise mst.SessionError("젬마는 모도리에 켜진 방에서만 돼 — 이 방을 먼저 켜")
    ensure_tunnel(model)
    sdir = Path(str(rec.get("stateDir") or ""))
    folder = files_dir(rec)
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    folder = Path(os.path.realpath(str(folder)))
    try:
        _seed(sdir, folder)
    except OSError as exc:
        raise mst.SessionError(f"올린 파일을 작업 폴더로 못 옮겼어: {exc}")
    _prepare_home(folder)
    _write_settings(rec, sdir)
    sid = str(rec.get("localSessionId") or "")
    if not sid:
        sid = str(uuid.uuid4())
        rec["localSessionId"] = sid
        mdr._update_session(rec, localSessionId=sid)
    has = mect.find_transcript(sid) is not None
    (sdir / _ACTIVE).write_text(model + "\n", encoding="utf-8")
    argv = ["claude", "--resume" if has else "--session-id", sid,
            "--setting-sources", "", "--restricted", "--strict-mcp-config", "--permission-mode", "dontAsk",
            "--tools", ",".join(_FILE_TOOLS),
            "--append-system-prompt", _rules(rec, folder),
            "--mcp-config", str(sdir / (PREFIX + "mcp.json")),
            "--settings", str(sdir / (PREFIX + "settings.json")),
            "--model", MODELS[model]["server"],
            "--disallowedTools", *_UNUSED]
    if first:
        argv += ["--", first]
    return folder, argv


def env(rec: dict[str, Any]) -> dict[str, str]:
    """계정 토큰(ACCOUNT_TOKEN_ENV)은 넣지 않는다."""
    model = str(rec.get("model") or "")
    conf = settings().get(model) or {}
    spec = MODELS[model]
    out = {"DISCORD_STATE_DIR": str(rec.get("stateDir") or ""), "MARINA_HOME": str(mst.marina_home())}
    for k in ("MARINA_DISCORD_API", "MARINA_CHANNELS_DIR"):
        if os.environ.get(k):
            out[k] = os.environ[k]
    out.update({
        "CLAUDE_CONFIG_DIR": str(home_dir()),
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{int(conf.get('localPort') or conf.get('port') or 0)}",
        "ANTHROPIC_AUTH_TOKEN": "local",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": spec["server"],
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(spec["context"]),
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(_MAX_OUTPUT),
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    })
    return out


def running_account(rec: dict[str, Any]) -> str:
    """tmux_start 에 넘길 계정 이름 — 지금 값을 그대로 돌려 방의 마지막 클로드 계정을 안 바꾼다."""
    import marina_room_launch as mla
    try:
        kept = (Path(str(rec.get("stateDir") or "")) / "account-running").read_text(encoding="utf-8").strip()
    except OSError:
        kept = ""
    return kept or mla.ACCOUNT_DEFAULT


def context_percent(path: Path, rec: dict[str, Any]) -> "float | None":
    import marina_discord_usage as usage
    try:
        used = usage.agent_usage_from_path(Path(path), "claude").get("usedTokens")
    except Exception:
        return None
    spec = MODELS.get(str(rec.get("model") or "")) or next(iter(MODELS.values()))
    return None if used is None else round(min(100.0, used * 100.0 / spec["context"]), 1)


# ── 답 누락 ──
_NO_ANSWER = "답을 못 만들었어 — 다시 말해 줘"


def _turn(transcript: Path, chans: "set[str]") -> "tuple[str, str, bool, str] | None":
    """이번 턴 = 마지막으로 사람이 넣은 글부터. (chat_id, message_id, reply 성공, 마지막 말) — 채널 지시가 아니면 None."""
    import marina_hooks_turn as mht
    import marina_room_rules as mru
    import marina_room_threads as mth
    try:
        lines = transcript.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    mark: "tuple[str, str] | None" = None
    uses: "set[str]" = set()
    failed: "set[str]" = set()
    last = ""
    for raw in lines:
        try:
            row = json.loads(raw)
            kind, content = row.get("type"), (row.get("message") or {}).get("content")
        except (ValueError, AttributeError):
            continue
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if kind == "attachment":              # 일하는 중 끼어든 글 — 새 지시다(mect.inbound_pairs 와 같은 읽기)
            att = row.get("attachment")
            if isinstance(att, dict) and att.get("type") == "queued_command":
                found = [m for m in mth._CHANNEL_TAG.findall(str(att.get("prompt") or "")) if m[0] in chans]
                if found:
                    mark, uses, failed, last = found[-1], set(), set(), ""
        elif kind == "user":
            results = [b for b in blocks if b.get("type") == "tool_result"]
            failed |= {str(b.get("tool_use_id")) for b in results if b.get("is_error")}
            if results or row.get("isMeta") or row.get("isCompactSummary"):
                continue
            found = [m for m in mth._CHANNEL_TAG.findall(raw) if m[0] in chans]
            said = content if isinstance(content, str) else "".join(str(b.get("text") or "") for b in blocks)
            keep = mark if said.startswith(mht.RESUME_TEXT[:20]) else None      # 재시작 뒤 이어받기 — 태그 없이 앞 지시를 잇는다
            mark, uses, failed, last = (found[-1] if found else keep), set(), set(), ""
        elif kind == "assistant":
            uses |= {str(b.get("id")) for b in blocks if b.get("type") == "tool_use" and b.get("name") == mru._MARINA_REPLY}
            text = content if isinstance(content, str) else "".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text")
            last = text.strip() or last
    return (mark[0], mark[1], bool(uses - failed), last) if mark else None


def reply_if_missing(rec: dict[str, Any], payload: dict[str, Any], dc: Any) -> None:
    """Stop — 이 턴에 성공한 reply 가 없으면 마지막 말을 마리나가 대신 보낸다(기존 reply 길: 기록 먼저, 지시당 한 번)."""
    import marina_discord_tools as dt
    import marina_room_threads as mth
    import marina_session as ms
    turn = _turn(Path(str(payload.get("transcript_path") or "/nonexistent")), set(mth.room_chans(rec)))
    if not turn or turn[2]:
        return
    chat_id, mid, _, last = turn
    mark = Path(str(rec.get("stateDir") or "")) / "local-answered"
    try:
        if mark.read_text(encoding="utf-8") == mid:
            return
    except OSError:
        pass
    text = str(payload.get("last_assistant_message") or "").strip() or last or _NO_ANSWER
    token = ms.read_token_file(ms.token_file(ms.load_config(), str(rec.get("project") or "")))
    dt._reply(rec, dc, token, {"chat_id": chat_id, "text": text, "reply_to": mid}, close=True)
    mark.write_text(mid, encoding="utf-8")


def cli_hook_tunnel(args: Any) -> int:
    """UserPromptSubmit — 도중에 끊긴 터널을 다음 글에서 다시 연다. 못 열면 채널에 알리고 0(글은 막지 않는다:
    주소가 127.0.0.1 로 고정이라 클로드 계정으로 새지 않고 오류로 끝난다)."""
    import marina_session as ms
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    rec = next((s for s in ms.load_sessions() if sdir and s.get("stateDir") == sdir), None)
    if not rec or not active(rec):
        return 0
    try:
        model = (Path(sdir) / _ACTIVE).read_text(encoding="utf-8").strip()
        ensure_tunnel(model)
    except (OSError, mst.SessionError) as exc:
        try:
            import marina_journal as mj
            mj.record(str(rec.get("channelId")), "note", key=f"n:lm:{time.time()}", text=f"✗ {exc}")     # 앱에서도 보이게
            cfg = ms.load_config()
            token = ms.read_token_file(ms.token_file(cfg, str(rec.get("project") or "")))
            ms.Discord(token).send_message(str(rec.get("channelId")), f"✗ {exc}")
        except Exception as post_exc:
            print(f"[marina] 젬마 터널 알림 실패: {post_exc!r}")
    return 0
