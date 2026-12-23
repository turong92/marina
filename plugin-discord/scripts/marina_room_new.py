"""새 방 만들기 — 프리플라이트·새 대화/개발 로비·새 작업 패널·슬러그·cmd_new(클로드·제미나이·코덱스)·adopt·ls"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_discord_rest as mdr
import marina_engine_claude as mec
import marina_engine_claude_transcript as mect
import marina_room_tools as mrt
import marina_tmux as mtx
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import marina_room_life as mrl
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_threads as mth
import marina_room_launch as mla


def preflight(cfg: dict[str, Any], dc: "ms.Discord | None", project: str, task: str,
              existing: Path | None = None, codex: bool = False, gemini: bool = False) -> dict[str, Any]:
    """아무것도 만들기 전에 전부 본다 — 하나라도 걸리면 SessionError. existing = 옮겨 올 대화의 기존 폴더.
    codex = 코덱스 방: claude 대신 codex 와 계정 폴더(auth.json)를 보고, 채널 겹침은 chat-bot 카테고리에서 본다.
    gemini = 제미나이 방: claude 대신 agy 를 보고, 채널 겹침은 프로젝트 카테고리에서 본다."""
    import marina_session as ms
    pc = mst.project_config(cfg, project) if dc else (cfg["projects"].get(project) or {})
    root = mst.project_root(project)
    if dc:
        mst.project_token_file(cfg, project)      # 프로젝트 토큰이면 전역으로 되돌아가지 않고 분명히 실패한다
    if not mtx._tmux_exe():
        raise mst.SessionError("'tmux' 를 찾지 못했어 (brew install tmux)")
    if codex:
        import marina_codex
        if not shutil.which("codex"):
            raise mst.SessionError("'codex' 를 찾지 못했어 (PATH 확인)")
        auth = marina_codex.codex_home(marina_codex.codex_cfg(cfg)["account"]) / "auth.json"
        if not auth.is_file() or auth.stat().st_size == 0:
            raise mst.SessionError(f"코덱스 계정 로그인이 없어: {auth} (CODEX_HOME={auth.parent} codex login)")
    elif gemini:
        if not shutil.which("agy"):
            raise mst.SessionError("'agy' 를 찾지 못했어 (brew install --cask antigravity-cli)")
    elif not shutil.which("claude"):
        raise mst.SessionError("'claude' 를 찾지 못했어 (PATH 확인)")
    wt = existing or root / ".claude" / "worktrees" / mst.worktree_dirname(task)
    name, sdir, chan = mst.tmux_name(project, task), mst.state_dir(project, task), mst.channel_name(task)
    if existing is None and wt.exists():
        raise mst.SessionError(f"워크트리가 이미 있어: {wt}")
    if existing is not None and any(s.get("kind") not in mru.CHAT_KINDS and mrl._same_root(s, existing) for s in ms.load_sessions()):
        raise mst.SessionError(f"이 폴더엔 이미 세션이 있어: {existing}")
    if ms.tmux_alive(name):
        raise mst.SessionError(f"tmux 세션이 이미 있어: {name}")
    if sdir.exists():
        raise mst.SessionError(f"상태 폴더가 이미 있어: {sdir}")
    if any(s.get("project") == project and s.get("task") == task for s in ms.load_sessions()):
        raise mst.SessionError(f"세션 기록이 이미 있어: {project}/{task}")
    if dc:
        dc.list_channels(cfg["guildId"])      # 토큰·서버 확인 — 워크트리를 만들기 전에(첫 실행에도)
    cat = str((marina_codex.codex_cfg(cfg) if codex else pc).get("categoryId") or "") if dc else ""
    if cat and mdr.find_text_channel(dc, cfg["guildId"], cat, chan):
        raise mst.SessionError(f"Discord 채널이 이미 있어: #{chan}")
    return {"root": root, "worktree": wt, "tmux": name, "stateDir": sdir, "channel": chan}


def cmd_new_chat(name: str, from_id: str = "", title: str = "", lobby: bool = False,
                 project: str = mdr.CHAT_PROJECT) -> dict[str, Any]:
    """워크트리 없는 채팅 세션. 한 채팅 프로젝트의 세션은 그 프로젝트 폴더 하나(기본 chat = 마리나 모바일 chat 방과
    같은 곳)를 함께 쓴다 — 그동안 만든 파일을 어느 채널에서든 본다. from_id 를 주면 그 대화의 복사본으로 이어 간다."""
    import marina_session as ms
    if name.startswith("."):
        raise mst.SessionError(f"채팅 이름은 '.' 으로 시작할 수 없어: {name!r}")
    if not lobby and name == mru.LOBBY_TASK:
        raise mst.SessionError(f"'{mru.LOBBY_TASK}' 는 로비 이름이라 쓸 수 없어")
    if not lobby and sum(1 for s in ms.load_sessions() if s.get("kind") == "chat") >= mru.CHAT_LIMIT:
        raise mst.SessionError(f"채팅방은 최대 {mru.CHAT_LIMIT}개까지야 — 안 쓰는 방을 정리한 뒤 다시 해")
    if from_id:
        try:
            if str(uuid.UUID(from_id)) != from_id.lower():
                raise ValueError
        except ValueError:
            raise mst.SessionError(f"대화 ID 형식이 아니야(UUID): {from_id!r}")
        if not mect.transcript_path(mth.chat_folder(project), from_id.lower()).is_file():
            raise mst.SessionError(f"chat 폴더의 대화가 아니야(기록 없음): {from_id}")
    cfg = ms.load_config()
    if not isinstance(cfg["projects"].get(project), dict):
        cfg["projects"][project] = {"categoryId": None, "allow": []}     # 허용 목록 비움 = chat 역할로만
        mst.save_config(cfg)
    dc = ms.Discord(mst.read_token(cfg))
    tmux, sdir = mst.tmux_name(project, name), mst.state_dir(project, name)
    chan = mru.LOBBY_CHANNEL if lobby else mst.channel_name(name)
    folder = mth.chat_folder(project)
    tf = mst.project_token_file(cfg, project)     # 프로젝트 토큰이면 전역으로 되돌아가지 않고 분명히 실패한다
    if not mtx._tmux_exe():
        raise mst.SessionError("'tmux' 를 찾지 못했어 (brew install tmux)")
    if not shutil.which("claude"):
        raise mst.SessionError("'claude' 를 찾지 못했어 (PATH 확인)")
    if ms.tmux_alive(tmux):
        raise mst.SessionError(f"tmux 세션이 이미 있어: {tmux}")
    if sdir.exists():
        raise mst.SessionError(f"상태 폴더가 이미 있어: {sdir}")
    if any(s.get("project") == project and s.get("task") == name for s in ms.load_sessions()):
        raise mst.SessionError(f"세션 기록이 이미 있어: {project}/{name}")
    dc.list_channels(cfg["guildId"])
    cat = str(cfg["projects"][project].get("categoryId") or "")
    if cat and mdr.find_text_channel(dc, cfg["guildId"], cat, chan):
        raise mst.SessionError(f"Discord 채널이 이미 있어: #{chan}")
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    mec.ensure_trusted(folder)
    folder = Path(os.path.realpath(str(folder)))
    record = {"project": project, "task": name, "kind": "chat-lobby" if lobby else "chat", "root": str(folder),
              "tmux": tmux, "stateDir": str(sdir), "rcName": mst.rc_name(project, name), "sessionId": str(uuid.uuid4()),
              "createdAt": int(time.time())}
    if title:
        record["title"] = title
    if from_id:
        record["forkedFrom"] = from_id.lower()
    channel_id = ""
    role_ok, registered = True, False
    try:
        cat, role_ok = mdr.ensure_chat_category(dc, cfg, project)
        mdr.ensure_archive(dc, cfg, project, cat)
        channel_id = dc.create_text_channel(cfg["guildId"], chan, cat, mru.LOBBY_TOPIC if lobby else title)
        mst.write_state_dir(sdir, channel_id, cfg["projects"][project].get("allow") or [], tf)
        (sdir / "inbox").mkdir(exist_ok=True)
        record["channelId"] = channel_id
        _register(record, False)        # 먼저 뜬 MCP 가 reply 도구를 빼지 않게 띄우기 전에 적는다
        registered = True
        mec.write_settings(sdir, chat_root=folder, lobby=lobby, room=channel_id, on=_modori_on(project, name))
        argv = mec.lobby_argv(project, name, record["sessionId"]) if lobby else \
            mec.chat_argv(project, name, record["sessionId"], from_id=from_id.lower(), room_dir=folder)
        ms.tmux_start(tmux, folder, argv, mrt.chat_env(sdir), notify_ref=f"{project}/{name}")
    except Exception as exc:
        mst.remove_state_dir(sdir)
        if registered:
            _unregister(record, False)
        if channel_id:
            try:
                dc.delete_channel(channel_id)
            except mst.SessionError:
                pass
        raise mst.SessionError(str(exc))
    warning = "" if role_ok else (
        f"Discord 에 '{project}' 역할이 없어 {project.upper()} 카테고리를 봇과 관리자만 볼 수 있어 — "
        f"역할을 만든 뒤 {project.upper()} 카테고리 권한에 {project} 역할(채널 보기·메시지 보내기·기록 보기)을 추가해")
    try:   # 첫 안내 — 실패해도 방은 연다
        if lobby:
            dc.send_message(channel_id, mru.LOBBY_GUIDE)
        else:      # 방에서 처음 보는 글 — 세션과 같은 봇 명의로
            ms.Discord(ms.read_token_file(tf)).send_message(channel_id, welcome_text(title or name, bool(from_id)))
    except mst.SessionError as exc:
        warning = (warning + " / " if warning else "") + f"안내 메시지 실패: {exc}"
    return dict(record, url=_url(cfg, record), warning=warning)


def welcome_text(title: str, forked: bool) -> str:
    lines = [f"💬 **여기는 '{title}' 대화방이야.** 그냥 편하게 말 걸면 돼."]
    if forked:
        lines.append("• 예전에 하던 대화를 그대로 기억하고 있어. 이어서 얘기하면 돼.")
    lines += ["• 검색, 자료 정리, 문서·표 만들기를 부탁해 봐. 만든 파일은 첨부로 보내 줄게.",
              "• 다른 주제는 #새-대화 에서 새 방을 열어 줘."]
    return "\n".join(lines)


def cmd_dev_lobby(project: str) -> dict[str, Any]:
    """개발 프로젝트 카테고리의 #새-작업 로비. 프로젝트 루트(이미 신뢰된 폴더)에서 도구 없는 제한 세션으로 뜬다.
    첨부 가드 기준은 레포가 아닌 빈 폴더(inbox) — 로비가 레포 파일을 보낼 일은 없다."""
    import marina_session as ms
    task = mru.LOBBY_TASK
    if any(s.get("project") == project and s.get("kind") == "dev-lobby" for s in ms.load_sessions()):
        raise mst.SessionError("이 프로젝트엔 로비가 이미 있어 ('marina session ls' 로 확인)")
    cfg = ms.load_config()
    pc = mst.project_config(cfg, project)
    mst.project_root(project)                     # 등록된 프로젝트인지
    dc = ms.Discord(mst.read_token(cfg))
    tmux, sdir = mst.tmux_name(project, task), mst.state_dir(project, task)
    root = sdir / "home"                      # 레포 루트에서 띄우면 레포 설정·훅·CLAUDE.md 가 섞일 수 있다(리뷰) → 빈 폴더
    tf = mst.project_token_file(cfg, project)     # 프로젝트 토큰이면 전역으로 되돌아가지 않고 분명히 실패한다
    if ms.tmux_alive(tmux) or sdir.exists():
        raise mst.SessionError(f"로비 흔적이 남아 있어: {tmux} / {sdir}")
    root.mkdir(parents=True)
    os.chmod(sdir, 0o700)
    root = Path(os.path.realpath(str(root)))
    mec.ensure_trusted(root)          # 새 폴더는 신뢰 확인창에서 멈추고 그동안 플러그인이 안 뜬다(실측)
    record = {"project": project, "task": task, "kind": "dev-lobby", "root": str(root), "tmux": tmux,
              "stateDir": str(sdir), "rcName": mst.rc_name(project, task), "sessionId": str(uuid.uuid4()), "createdAt": int(time.time())}
    channel_id = ""
    try:
        cat = mdr.ensure_category(dc, cfg, project)
        mdr.ensure_archive(dc, cfg, project, cat)
        channel_id = dc.create_text_channel(cfg["guildId"], mru.DEV_LOBBY_CHANNEL, cat, mru.DEV_LOBBY_TOPIC)
        mst.write_state_dir(sdir, channel_id, pc.get("allow") or [], tf)
        (sdir / "inbox").mkdir(exist_ok=True)
        mec.write_settings(sdir, chat_root=sdir / "inbox", lobby=True)
        ms.tmux_start(tmux, root, mec.lobby_argv(project, task, record["sessionId"], dev=True), mrt.chat_env(sdir),
                   notify_ref=f"{project}/{task}")
    except Exception as exc:
        mst.remove_state_dir(sdir)
        if channel_id:
            try:
                dc.delete_channel(channel_id)
            except mst.SessionError:
                pass
        raise mst.SessionError(str(exc))
    record["channelId"] = channel_id
    items = ms.load_sessions()
    items.append(record)
    ms.save_sessions(items)
    try:
        dc.send_message(channel_id, mru.DEV_LOBBY_GUIDE)
    except mst.SessionError:
        pass
    try:
        ensure_new_panel(project)
    except mst.SessionError:
        pass                                  # 패널은 봇 틱이 다시 보장한다
    return dict(record, url=f"https://discord.com/channels/{cfg['guildId']}/{channel_id}", warning="")


CODEX_NEW_TOPIC = "코덱스로 새 작업(워크트리+채널)을 여는 곳 — 버튼을 눌러. 여기선 대화하지 않아"


CODEX_NEW_PANEL_TEXT = "🛠 **코덱스로 새 작업이 필요해?** 프로젝트 버튼을 누르고 뭘 할지 한 줄로 적어 줘 — 워크트리·채널·코덱스 세션을 열어 줄게."


NEW_PANEL_TEXT = "🛠 **새 작업이 필요해?** 버튼을 누르고 뭘 할지 한 줄로 적어 줘 — 워크트리·채널·세션을 열어 줄게."


def ensure_new_panel(project: str) -> bool:
    """dev 로비에 '새 작업 열기' 버튼 패널을 고정으로 하나만. 있으면 그대로(False), 새로 올렸으면 True."""
    import marina_session as ms
    lobby = next((s for s in ms.load_sessions() if s.get("project") == project and s.get("kind") == "dev-lobby"), None)
    if not lobby or not lobby.get("channelId"):
        return False
    cfg = ms.load_config()
    pc = mst.project_config(cfg, project)
    dc = ms.Discord(mst.read_token(cfg))
    ch = str(lobby["channelId"])
    cur = pc.get("newPanel")
    if isinstance(cur, dict) and cur.get("channelId") == ch and cur.get("messageId") and \
            dc.message_exists(ch, str(cur["messageId"])):
        return False
    button = {"type": 1, "components": [{"type": 2, "style": 1, "label": "🛠 새 작업 열기",
                                          "custom_id": f"marina-new:{project}"}]}
    mid = dc.post_panel(ch, NEW_PANEL_TEXT, [button])
    if not mid:
        raise mst.SessionError("패널 메시지 ID 를 못 받았어")
    try:
        dc.pin(ch, mid)
    except mst.SessionError:
        pass                                  # pin 실패(권한·50개 제한)해도 패널은 쓸 수 있다
    cfg = ms.load_config()                       # 올리는 사이 바뀐 설정을 덮지 않게 다시 읽어 그 키만 고친다
    mst.project_config(cfg, project)["newPanel"] = {"channelId": ch, "messageId": mid}
    mst.save_config(cfg)
    return True


CODEX_PANEL_MAX = 25                       # 버튼 줄 5개 × 5개


def codex_panel_projects(cfg: dict[str, Any]) -> list[str]:
    """코덱스 #새-작업 버튼의 프로젝트: 설정 codex.projects, 없으면 지금 코덱스 방이 하나라도 있는 프로젝트. 설정에 없는 프로젝트는 뺀다."""
    import marina_session as ms
    import marina_codex
    want = marina_codex.codex_cfg(cfg).get("projects")
    if not isinstance(want, list):
        want = [s.get("project") for s in ms.load_sessions() if marina_codex.is_room(s)]
    out: list[str] = []
    for p in want:
        if isinstance(p, str) and p in cfg["projects"] and p not in out:
            out.append(p)
    return sorted(out)[:CODEX_PANEL_MAX]


def ensure_codex_hub() -> bool:
    """chat-bot(코덱스) 카테고리의 #자료실과 #새-작업 버튼 패널(세션 없음)을 보장한다. 봇 틱이 부른다.
    카테고리가 Discord 에 실제로 없으면 아무것도 안 한다(다시 만드는 건 코덱스 방 만들기뿐). 프로젝트 목록이 비면 자료실·새-작업도 안 만든다.
    패널을 새로 올렸으면 True(목록이 바뀐 옛 패널은 고치기만 해 False)."""
    import marina_session as ms
    import marina_codex
    cfg = ms.load_config()
    cat = str(marina_codex.codex_cfg(cfg).get("categoryId") or "")
    if not cat:
        return False
    dc = ms.Discord(mst.read_token(cfg))
    guild = str(cfg["guildId"])
    if not any(str(c.get("id")) == cat and c.get("type") == 4 for c in dc.list_channels(guild)):
        return False
    projects = codex_panel_projects(cfg)
    if not projects:
        return False
    mdr.ensure_codex_archive(dc, cfg, cat)

    def codex_now() -> dict[str, Any]:         # 저장 직전 설정을 다시 읽어 그 키만 고친다
        fresh = ms.load_config()
        fresh["codex"] = marina_codex.codex_cfg(fresh)
        return fresh

    cc = cfg["codex"]
    ch = str(cc.get("newChannelId") or "")
    if not (ch and ch in mdr.channel_ids(dc, guild)):
        ch = dc.create_text_channel(guild, mru.DEV_LOBBY_CHANNEL, cat, CODEX_NEW_TOPIC)
        fresh = codex_now()
        fresh["codex"]["newChannelId"] = ch
        mst.save_config(fresh)
    cur = cc.get("newPanel")
    rows = [{"type": 1, "components": [{"type": 2, "style": 1, "label": f"🛠 {p} 새 작업 (코덱스)"[:80], "custom_id": f"marina-new:{p}"}
                                        for p in projects[i:i + 5]]} for i in range(0, len(projects), 5)]
    if isinstance(cur, dict) and cur.get("channelId") == ch and cur.get("messageId") and \
            dc.message_exists(ch, str(cur["messageId"])):
        if cur.get("projects") == projects:
            return False
        dc.edit_panel(ch, str(cur["messageId"]), CODEX_NEW_PANEL_TEXT, rows)        # 목록이 바뀌면 옛 패널을 고친다(쌓지 않는다)
        fresh = codex_now()
        fresh["codex"]["newPanel"] = {"channelId": ch, "messageId": str(cur["messageId"]), "projects": projects}
        mst.save_config(fresh)
        return False
    mid = dc.post_panel(ch, CODEX_NEW_PANEL_TEXT, rows)
    if not mid:
        raise mst.SessionError("패널 메시지 ID 를 못 받았어")
    try:
        dc.pin(ch, mid)
    except mst.SessionError:
        pass
    fresh = codex_now()
    fresh["codex"]["newPanel"] = {"channelId": ch, "messageId": mid, "projects": projects}
    mst.save_config(fresh)
    return True


RESERVED_SLUGS = frozenset(("dev", "develop", "main", "master", "prod", "production", "staging", "release", "head"))


def _branches(project: str) -> "set[str]":
    import marina_session as ms
    r = subprocess.run(["git", "-C", str(mst.project_root(project)), "for-each-ref", "--format=%(refname)",
                        "refs/heads", "refs/remotes/origin"], capture_output=True, text=True)
    out = set()
    for ref in r.stdout.split() if r.returncode == 0 else []:
        out.add(ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref[len("refs/remotes/origin/"):])
    return out


def ask_small(prompt: str, timeout: float, model: str = "haiku") -> str:
    """작은 모델에 한 번 — 깨끗한 env, 도구·설정·세션 저장 없음, 빈 폴더. 글은 stdin 으로(명령줄에 안 남게).
    실패·시간 초과면 빈 값."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    env["ENABLE_CLAUDEAI_MCP_SERVERS"] = "false"      # 형의 claude.ai 커넥터를 끈다(chat_env 와 같게)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run(["claude", "-p", "--model", model, "--tools", "", "--strict-mcp-config", "--setting-sources", "",
                                "--no-session-persistence"],
                               input=prompt, capture_output=True, text=True, timeout=timeout, env=env, cwd=tmp)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""
    return (r.stdout or "") if r.returncode == 0 else ""


def suggest_slug(text: str) -> str:
    """haiku 로 영문 slug 한 번(깨끗한 env, 20초). 실패·형식 불일치면 task-MMDD-HHMM."""
    fallback = time.strftime("task-%m%d-%H%M")
    prompt = ("아래 작업을 나타내는 짧은 영어 이름을 하나만 답해. 영문 소문자·숫자·하이픈만, 40자 이내, 다른 말은 쓰지 마.\n"
              "예: refund-bug-fix\n\n작업: " + text)
    lines = ask_small(prompt, 20).strip().splitlines()
    cand = lines[0].strip().strip("`'\"").lower() if lines else ""
    return cand if mrt._SLUG.fullmatch(cand) and cand not in RESERVED_SLUGS else fallback


def unique_slug(project: str, slug: str) -> str:
    """같은 slug 의 워크트리·세션 기록·상태 폴더·git 브랜치가 이미 있거나 dev·main 같은 예약어면 -2, -3 …"""
    import marina_session as ms
    root = mst.project_root(project)
    items = ms.load_sessions()
    branches = _branches(project)
    n = 1
    while True:
        cand = slug if n == 1 else f"{slug}-{n}"
        if not (cand in RESERVED_SLUGS or cand in branches or (root / ".claude" / "worktrees" / mst.worktree_dirname(cand)).exists()
                or any(s.get("project") == project and s.get("task") == cand for s in items)
                or mst.state_dir(project, cand).exists()):
            return cand
        n += 1


def extract_base(project: str, text: str) -> str:
    """'<브랜치>에서' 꼴(여러 개면 '…에서 시작' 우선, 그다음 마지막)이고 실제로 있는 브랜치만. origin 에 있으면 origin/<b>
    (먼저 fetch), 로컬뿐이면 로컬. 없으면 빈 값(기본 = main)."""
    import marina_session as ms
    pat = r"(?<![A-Za-z0-9._/-])([A-Za-z0-9][A-Za-z0-9._/-]*)에서"
    cands = re.findall(pat, text)
    if not cands:
        return ""
    cands = [c for c in re.findall(pat + r"\s*시작", text)][::-1] + cands[::-1]      # 우선순위 순
    root = str(mst.project_root(project))
    try:
        subprocess.run(["git", "-C", root, "fetch", "--quiet", "origin"], capture_output=True, timeout=30,
                       env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except (OSError, subprocess.SubprocessError):
        pass
    r = subprocess.run(["git", "-C", root, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes/origin"],
                       capture_output=True, text=True)
    refs = set(r.stdout.split()) if r.returncode == 0 else set()
    for c in cands:
        if f"refs/remotes/origin/{c}" in refs:
            return f"origin/{c}"
        if f"refs/heads/{c}" in refs:
            return c
    return ""


def task_title(text: str) -> str:
    """채널 주제·제목. open_chat 과 같은 문자(@ < > 줄바꿈 백틱)는 거른다."""
    line = re.sub(r"[@<>`]+", " ", (text.strip().splitlines() or [""])[0])
    line = re.sub(r"\s+", " ", line).strip()
    if not line:
        return "새 작업"
    return line if len(line) <= 40 else line[:40] + "…"


def new_task_first_prompt(text: str, who: str = "형", channel: str = "", mid: str = "", uid: str = "") -> str:
    """첫 지시. 메시지 ID 가 있으면 다른 들어오는 메시지와 같은 <channel …> 태그로 감싸 reply_to·progress 가 자연스럽게."""
    note = ("[Discord 새 작업 버튼] 위 메시지는 형이 이 작업으로 채널을 열며 남긴 첫 지시야. 이걸 받아 시작해. "
            "진행·결과·질문은 이 채널 reply 로.")
    if not (channel and mid):
        return f"[Discord 새 작업 버튼] 형이 이 작업으로 채널을 열었어: {text}\n" + note.split("야. ", 1)[1]
    who = re.sub(r"[\s\"<>`@\\]+", " ", who).strip()[:40] or "형"
    body = text.replace("</channel", "<\u200b/channel")
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    by = f' user_id="{uid}"' if uid.isdigit() else ""
    return (f'<channel source="plugin:discord:discord" chat_id="{channel}" message_id="{mid}" user="{who}"{by} ts="{ts}">\n'
            f'{body}\n</channel>\n{note}')


def cmd_new(project: str, task: str, base: str = "", start: bool = True, from_id: str = "",
            title: str = "", first: Any = "", codex: bool = False, gemini: bool = False,
            discord: str = "need", model: str = "", effort: str = "",
            scope: Any = contextlib.nullcontext) -> dict[str, Any]:
    """first = 첫 지시 글, 또는 채널 ID 를 받아 글을 돌려주는 함수(채널을 만든 뒤 조립 — 세션이 자기 채널·메시지를 알게).
    codex = 코덱스 방: 채널은 chat-bot 카테고리, tmux 안에서 claude 대신 codex.
    discord = need|auto|off(_discord). need 가 아니면 방을 모도리에 켠다."""
    import marina_session as ms
    if codex and gemini:
        raise mst.SessionError("--codex 와 --gemini 는 같이 못 써")
    extra = {k: v for k, v in (("model", model), ("effort", effort)) if v}
    if discord != "need" and (from_id or mth.is_chat_project(project)):
        raise mst.SessionError("채팅 프로젝트·--from 은 채널 없이 못 만들어")
    if codex or gemini:
        if from_id or mth.is_chat_project(project):
            raise mst.SessionError("--codex·--gemini 는 개발 방(워크트리)만 — --from·채팅 프로젝트와 같이 못 써")
        return (_cmd_new_codex if codex else _cmd_new_gemini)(project, task, base, start, title, first, discord, extra, scope)
    if mth.is_chat_project(project):
        return cmd_new_chat(task, from_id, title=title, project=project)
    if from_id:
        return cmd_adopt(project, task, from_id)
    cfg, dc = _discord(discord, project)
    modori = discord != "need"
    plan = preflight(cfg, dc, project, task)
    wt = mla.worktree_create(project, task, base)
    warning = mla.marina_start(wt) if start else ""
    sdir: Path = plan["stateDir"]
    record: dict[str, Any] = {"project": project, "task": task, "root": str(wt), "channelId": "",
                              "tmux": plan["tmux"], "stateDir": str(sdir), "rcName": mst.rc_name(project, task),
                              "createdAt": int(time.time()), **extra}
    if title:
        record["title"] = title
    channel_id = ""
    registered = False
    try:
        def _make() -> str:
            cat = mdr.ensure_category(dc, cfg, project)
            mdr.ensure_archive(dc, cfg, project, cat)
            return dc.create_text_channel(cfg["guildId"], plan["channel"], cat, title)
        channel_id = _channel(dc, discord, record, _make)
        mst.write_state_dir(sdir, channel_id, (cfg["projects"].get(project) or {}).get("allow") or [], ms.token_file(cfg, project))
        _register(record, modori)   # 설정·argv·먼저 뜬 MCP 가 기록을 보게 띄우기 전에 적는다
        registered = True
        mec.write_settings(sdir, on=_modori_on(project, task))
        if callable(first):
            try:
                first = first(channel_id)
            except Exception:
                first = ""
        import marina_accounts as mac
        import marina_hooks_turn as mht
        if mht.session_per_task_on({"project": project, "task": task}):   # 먼저 켠 방만(형 12-21 '이 방만 먼저') — 스위치 밖 방은 지금 규칙
            _acct, route_why, undo_route = mac.route_launch(sdir)    # 새 방 첫 기동 — 여유 있는 계정으로(세션 라우팅)
        else:
            route_why, undo_route = "", (lambda: None)
        try:
            with scope():
                ms.tmux_start(plan["tmux"], wt, mec.claude_argv(project, task, first=first), mla.session_env(sdir),
                           notify_ref=f"{project}/{task}")
        except Exception as exc:
            if route_why != "headroom":
                raise
            undo_route()                                               # 고른 계정으로 못 떴다 — 지금 규칙으로 한 번 더
            with scope():
                ms.tmux_start(plan["tmux"], wt, mec.claude_argv(project, task, first=first), mla.session_env(sdir),
                           notify_ref=f"{project}/{task}")
        if route_why == "all-busy" and not record.get("noChannel"):                                     # 클로드 계정이 다 찼을 수 있다 — 코덱스로 할지 묻기(진짜 다 찼을 때만, 실패는 로그)
            import marina_discord_ask as mda
            mda.route_ask(sdir, channel_id, f"{project}/{task}", first=first)
    except Exception as exc:
        mst.remove_state_dir(sdir)
        if registered:
            _unregister(record, modori)
        if channel_id and not record.get("noChannel"):
            try:
                dc.delete_channel(channel_id)
            except mst.SessionError:
                pass
        raise mst.SessionError(f"{exc}\n워크트리는 남겨 뒀어: {wt} (필요 없으면 대시보드에서 삭제)")
    mrl.lock_root(record)
    return dict(record, url=_url(cfg, record), warning=warning)

def _discord(discord: str, project: str) -> "tuple[dict[str, Any], ms.Discord | None]":
    """discord: need = 지금처럼(안 되면 실패) · auto = 안 되면(불통·설정 없음) 채널 없이 · off = 채널 없이."""
    import marina_session as ms
    if discord != "off":
        try:
            cfg = ms.load_config()
            dc = ms.Discord(mst.read_token(cfg))
            if discord == "auto":
                mst.project_config(cfg, project)
                mst.project_token_file(cfg, project)
                dc.list_channels(cfg["guildId"])
            return cfg, dc
        except mst.SessionError:
            if discord != "auto":
                raise
    return mst.offline_config(), None


def _channel(dc: "ms.Discord | None", discord: str, record: dict[str, Any], make: Any) -> str:
    """디코 채널 id. 디코 없이 만들면 marina 가 만든 시간순 id 이고 방 기록에 noChannel."""
    if dc is not None:
        try:
            record["channelId"] = make()
            return record["channelId"]
        except mst.SessionError:
            if discord != "auto":
                raise
    import marina_journal as mj
    record.update(channelId=mj.new_mid(), noChannel=True)
    return record["channelId"]


def _register(record: dict[str, Any], modori: bool) -> None:
    import marina_session as ms
    with mst.sessions_lock():
        items = ms.load_sessions()
        items.append(record)
        ms.save_sessions(items)
    if modori:
        try:
            mst.set_modori_room(f"{record['project']}/{record['task']}", True)
        except Exception:
            _unregister(record)          # 켜지 못한 방의 기록을 남기지 않는다
            raise


def _unregister(record: dict[str, Any], modori: bool = True) -> None:
    """띄우기 전에 적어 둔 방 — 실패하면 지운다. modori = 모도리에 켠 것도 끈다."""
    import marina_session as ms
    ref = (record["project"], record["task"])
    with mst.sessions_lock():
        ms.save_sessions([x for x in ms.load_sessions() if (x.get("project"), x.get("task")) != ref])
    if not modori:
        return
    try:
        mst.set_modori_room("/".join(ref), False)
    except mst.SessionError:
        pass


def _modori_on(project: str, task: str) -> bool:
    import marina_journal as mj
    return mj.is_on(project, task)


def _url(cfg: dict[str, Any], record: dict[str, Any]) -> str:
    return "" if record.get("noChannel") else f"https://discord.com/channels/{cfg['guildId']}/{record['channelId']}"


def _cmd_new_gemini(project: str, task: str, base: str, start: bool, title: str, first: Any = "",
                    discord: str = "need", extra: "dict[str, str] | None" = None, scope: Any = contextlib.nullcontext) -> dict[str, Any]:
    """제미나이 방 만들기 — _cmd_new_codex 와 같은 순서·같은 되돌리기. 달라지는 곳: 채널은 프로젝트 카테고리(코덱스는 chat-bot),
    tmux 안에서 agy, 첫 안내는 @제미나이 봇 이름으로."""
    import marina_session as ms
    import marina_mention
    import marina_engine
    mod = marina_engine.engine_of({"kind": "gemini"})
    cfg, dc = _discord(discord, project)
    modori = discord != "need"
    if dc and "gemini" not in marina_mention.available():
        raise mst.SessionError("@제미나이 봇 토큰이 없어 — 멘션 봇 설정부터")
    plan = preflight(cfg, dc, project, task, gemini=True)
    wt = mla.worktree_create(project, task, base)
    warning = mla.marina_start(wt) if start else ""
    sdir: Path = plan["stateDir"]
    record = {"project": project, "task": task, "root": str(wt), "kind": mod.KIND,
              "tmux": plan["tmux"], "stateDir": str(sdir), "createdAt": int(time.time()), **(extra or {})}
    if title:
        record["title"] = title
    channel_id = ""
    registered = False
    try:
        def _make() -> str:
            cat = mdr.ensure_category(dc, cfg, project)
            mdr.ensure_archive(dc, cfg, project, cat)
            return dc.create_text_channel(cfg["guildId"], plan["channel"], cat, title or "제미나이 작업 방")
        channel_id = _channel(dc, discord, record, _make)
        mst.write_state_dir(sdir, channel_id, (cfg["projects"].get(project) or {}).get("allow") or [],
                            mod.room_token_file(cfg, project) if dc else ms.token_file(cfg, project))
        if modori:
            _register(record, True)
            registered = True
        if callable(first):
            try:
                first = first(channel_id)
            except Exception:
                first = ""
        with scope():
            ms.tmux_start(plan["tmux"], wt, mod.argv(record, first=first), mod.env(record),
                       notify_ref=f"{project}/{task}", account=mod.KIND)
    except Exception as exc:
        mst.remove_state_dir(sdir)
        if registered:
            _unregister(record)
        if channel_id and not record.get("noChannel"):
            try:
                dc.delete_channel(channel_id)
            except mst.SessionError:
                pass
        raise mst.SessionError(f"{exc}\n워크트리는 남겨 뒀어: {wt} (필요 없으면 대시보드에서 삭제)")
    if not modori:
        _register(record, False)
    mrl.lock_root(record)
    if record.get("noChannel"):
        return dict(record, url="", warning=warning)
    try:
        marina_mention.post_as("gemini", channel_id,
                               "♊ 제미나이 작업 방이야. 여기 쓰는 글은 멘션 없이 내가 다 받아서 이 방 워크트리에서 일해. "
                               "일하는 동안 온 글은 대기열에 넣었다가 끝난 뒤 이어서 받아.")
    except Exception as exc:
        warning = (warning + " / " if warning else "") + f"안내 메시지 실패: {exc}"
    return dict(record, url=f"https://discord.com/channels/{cfg['guildId']}/{channel_id}", warning=warning)


def _cmd_new_codex(project: str, task: str, base: str, start: bool, title: str, first: Any,
                   discord: str = "need", extra: "dict[str, str] | None" = None, scope: Any = contextlib.nullcontext) -> dict[str, Any]:
    """코덱스 방 만들기 — cmd_new 와 같은 순서·같은 되돌리기. 달라지는 곳: 카테고리·자료실(chat-bot 의 것)·claude 설정 파일 없음."""
    import marina_session as ms
    import marina_codex
    import marina_engine
    cfg, dc = _discord(discord, project)
    modori = discord != "need"
    plan = preflight(cfg, dc, project, task, codex=True)
    account = marina_codex.codex_cfg(cfg)["account"]
    wt = mla.worktree_create(project, task, base)
    warning = mla.marina_start(wt) if start else ""
    sdir: Path = plan["stateDir"]
    record = {"project": project, "task": task, "root": str(wt), "kind": marina_codex.KIND, "codexAccount": account,
              "tmux": plan["tmux"], "stateDir": str(sdir), "createdAt": int(time.time()), **(extra or {})}
    eng = marina_engine.engine_of(record)
    if title:
        record["title"] = title
    channel_id = ""
    registered = False
    try:
        def _make() -> str:
            cat = mdr.ensure_codex_category(dc, cfg)
            mdr.ensure_codex_archive(dc, cfg, cat)
            return dc.create_text_channel(cfg["guildId"], plan["channel"], cat, title)
        channel_id = _channel(dc, discord, record, _make)
        mst.write_state_dir(sdir, channel_id, (cfg["projects"].get(project) or {}).get("allow") or [], ms.token_file(cfg, project))
        if modori:
            _register(record, True)
            registered = True
        if callable(first):
            try:
                first = first(channel_id)
            except Exception:
                first = ""
        with scope():
            ms.tmux_start(plan["tmux"], wt, eng.argv(record, first=first), eng.env(record),
                       notify_ref=f"{project}/{task}", account=account)
    except Exception as exc:
        mst.remove_state_dir(sdir)
        if registered:
            _unregister(record)
        if channel_id and not record.get("noChannel"):
            try:
                dc.delete_channel(channel_id)
            except mst.SessionError:
                pass
        raise mst.SessionError(f"{exc}\n워크트리는 남겨 뒀어: {wt} (필요 없으면 대시보드에서 삭제)")
    if not modori:
        _register(record, False)
    mrl.lock_root(record)
    return dict(record, url=_url(cfg, record), warning=warning)


def cmd_adopt(project: str, task: str, from_id: str) -> dict[str, Any]:
    """하던 개발 대화를 Discord 채널로 옮긴다: 워크트리를 만들지 않고 그 대화가 돌던 폴더에서 복사본으로 잇는다.
    실행 환경(marina start)은 건드리지 않는다 — 이미 떠 있을 수 있다."""
    import marina_session as ms
    mst._check_task(task)
    from_id = mst._check_uuid(from_id)
    tr = mect.find_transcript(from_id)
    if not tr:
        raise mst.SessionError(f"대화를 찾지 못했어: {from_id}")
    cwd = mect.conversation_home(tr)
    root = mst.project_root(project)
    here = Path(os.path.realpath(cwd)) if cwd else None
    wtroot = root / ".claude" / "worktrees"
    if here is not None and str(here).startswith(str(wtroot) + os.sep) and here.parent != wtroot:
        raise mst.SessionError(f"워크트리 안 하위 폴더에서 띄운 대화는 옮길 수 없어(워크트리 폴더에서 띄운 대화만): {here}")
    inside = here is not None and (here == root or here.parent == wtroot)   # 워크트리 경계 = 세션 root(리뷰 1)
    if not inside:
        raise mst.SessionError(f"그 대화는 프로젝트 '{project}' 의 폴더에서 한 게 아니야: {cwd or '?'}")
    if not here.is_dir():
        raise mst.SessionError(f"그 대화의 폴더가 지워졌어(워크트리 삭제됨): {here}")
    cfg = ms.load_config()
    dc = ms.Discord(mst.read_token(cfg))
    plan = preflight(cfg, dc, project, task, existing=here)
    sdir: Path = plan["stateDir"]
    record = {"project": project, "task": task, "root": str(here), "tmux": plan["tmux"], "stateDir": str(sdir),
              "rcName": mst.rc_name(project, task), "sessionId": str(uuid.uuid4()), "forkedFrom": from_id,
              "createdAt": int(time.time())}
    channel_id, registered = "", False
    try:
        cat = mdr.ensure_category(dc, cfg, project)
        mdr.ensure_archive(dc, cfg, project, cat)
        channel_id = dc.create_text_channel(cfg["guildId"], plan["channel"], cat)
        mst.write_state_dir(sdir, channel_id, mst.project_config(cfg, project).get("allow") or [], ms.token_file(cfg, project))
        record["channelId"] = channel_id
        _register(record, False)
        registered = True
        mec.write_settings(sdir, on=_modori_on(project, task))
        ms.tmux_start(plan["tmux"], here, mec.claude_argv(project, task, session_id=record["sessionId"], from_id=from_id),
                   mla.session_env(sdir), notify_ref=f"{project}/{task}")
    except Exception as exc:
        mst.remove_state_dir(sdir)
        if registered:
            _unregister(record, False)
        if channel_id:
            try:
                dc.delete_channel(channel_id)
            except mst.SessionError:
                pass
        raise mst.SessionError(str(exc))
    mrl.lock_root(record)
    try:
        dc.send_message(channel_id, f"🔁 하던 대화를 이어받았어 — `{here}`. 여기서 이어서 지시하면 돼.")
    except mst.SessionError:
        pass
    return dict(record, url=f"https://discord.com/channels/{cfg['guildId']}/{channel_id}", warning="")


def cmd_ls() -> list[dict[str, Any]]:
    import marina_session as ms
    items = ms.load_sessions()
    ids: set[str] | None = None
    if items:
        try:
            cfg = ms.load_config()
            ids = mdr.channel_ids(ms.Discord(mst.read_token(cfg)), cfg["guildId"])
        except mst.SessionError:
            ids = None                       # Discord 를 못 봐도 목록은 보여준다
    return [dict(s, alive=ms.tmux_alive(str(s.get("tmux") or "")), alias=mst.room_alias_of(s),
                 channel=None if ids is None else str(s.get("channelId")) in ids) for s in items]


# ── 명령줄(marina session lobby·new·ls) — marina_session.main 이 부른다 ────────────────

def cli_lobby(a: Any) -> None:
    import marina_session as ms
    if a.project and not mth.is_chat_project(a.project):
        r = cmd_dev_lobby(a.project)
        print(f"✓ 로비: #{mru.DEV_LOBBY_CHANNEL} ({a.project})")
        print(f"  Discord: {r['url']}")
        return
    lobby_project = a.project or mdr.CHAT_PROJECT
    if any(s.get("kind") == "chat-lobby" and s.get("project") == lobby_project for s in ms.load_sessions()):
        raise mst.SessionError("로비가 이미 있어 ('marina session ls' 로 확인)")
    r = cmd_new_chat(mru.LOBBY_TASK, lobby=True, project=lobby_project)
    print(f"✓ 로비: #{mru.LOBBY_CHANNEL}")
    print(f"  Discord: {r['url']}")
    if r["warning"]:
        print("  ⚠ " + r["warning"], file=sys.stderr)


def _remote_control() -> bool:
    try:
        return mst.load_config().get("remoteControl") is not False
    except mst.SessionError:          # 디코 설정이 반쯤(--no-discord)
        return True


def cli_new(a: Any) -> None:
    import marina_session as ms
    first = ""
    if a.first_file:
        try:
            first = Path(a.first_file).expanduser().read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            raise mst.SessionError(f"--first-file 을 못 읽었어: {exc}")
    if first.startswith("-"):
        first = " " + first          # claude 가 옵션으로 읽지 않게
    if (a.model or a.effort or a.first_file) and (a.from_id or mth.is_chat_project(a.project)):
        raise mst.SessionError("채팅 프로젝트·--from 은 --model·--effort·--first-file 을 못 받아")
    r = ms.cmd_new(a.project, a.task, a.base, start=not a.no_start, from_id=a.from_id, title=a.title, codex=a.codex,
                   gemini=a.gemini, first=first, discord="off" if a.no_discord else "need", model=a.model, effort=a.effort)
    print(f"✓ 세션: {r['project']}/{r['task']}")
    print(f"  Discord: {r['url'] or '채널 없음(모도리에서)'}")
    if r.get("kind") == "chat":
        print(f"  폴더: {r['root']}")
        if not r["warning"]:
            print(f"  {r['project'].upper()} 카테고리는 {r['project']} 역할에게만 보여 — "
                  f"여기에 들일 사람에게 Discord 에서 {r['project']} 역할만 붙이면 돼")
    elif r.get("rcName") and _remote_control():
        print(f"  Remote Control: {r['rcName']}  (claude.ai/code · 모바일 앱)")
    if r.get("tmux"):
        print(f"  들여다보기: marina session attach {r['project']}/{r['task']}  (나오기: Ctrl-b d)")
    if r["warning"]:
        print("  ⚠ " + r["warning"], file=sys.stderr)


def cli_ls(a: Any) -> None:
    import marina_daemon as mdm
    if not a.json:
        mdm._off_notice()
    rows = cmd_ls()
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif not rows:
        print("세션 없음")
    for s in ([] if a.json else rows):
        ch = "채널 ?" if s["channel"] is None else ("채널 있음" if s["channel"] else "채널 없음")
        name = mst.room_label(f"{s['project']}/{s['task']}", alias=s.get("alias") or "")
        print(f"{name}\t{'켜짐' if s['alive'] else '꺼짐'}\t{ch}\t{s['root']}")
