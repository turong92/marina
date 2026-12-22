"""봇의 새 지시·새 작업 패널·크래시 재기동·봇 프로세스 명령 (marina_discord_bot 에서 뗌, 엔진 나누기 E6-9)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_session as ms
import os
import shutil
import sys
import threading


CRASH_GRACE_S = 20.0        # 꺼진 걸 본 뒤 이만큼 기다려 판단 — 스스로 끝난 방의 종료 알림(notify-exit)이 내림 표식을 남길 시간


CRASH_MAX_RESUME = 3        # 한 판에 다시 켜는 방 — 서버째 꺼졌을 때 열 방이 한꺼번에 claude 를 띄우지 않게(나머지는 다음 판)


CRASH_TEXT = ("[마리나] 이 방 세션이 일하던 중에 갑자기 꺼졌다가 방금 다시 켜졌어. 뒤에서 돌던 셸·에이전트도 같이 꺼졌어. "
              "하던 일이 어디까지 됐는지 확인하고 이어서 해 줘. 끝나면 Discord reply 로 보고해.")


CRASH_NOTICE = "⚠ 일하던 중에 이 방 세션이 갑자기 꺼졌어 — {how}"


def _spawn_bg(fn: Any) -> None:
    """다시 켜기(로그인 셸 환경·부팅 대기로 수 초~수십 초)는 데몬 루프 밖에서 — typing·#상태가 멈추지 않게(리뷰 I3)."""
    threading.Thread(target=fn, daemon=True).start()


def _crash_resume(rec: dict[str, Any], ref: str, ch: str, now: float) -> None:
    import marina_discord_bot as mb
    import marina_discord_wake as mw
    # 따로 도는 스레드라 판 캐시(스레드별)가 없다 — tmux 를 지금 새로 읽는다(리뷰 M2)
    if ms.tmux_alive(str(rec.get("tmux") or "")):
        return                              # 그사이 깨우기·재시작이 띄웠다
    try:
        ok = mw._resume_interrupted(rec, now, text=CRASH_TEXT)
    except Exception as exc:
        mb._log(f"crash {ref}: 다시 켜기 실패 {exc!r}")
        ok = False
    if not ok and ms.tmux_alive(str(rec.get("tmux") or "")):
        return                              # 잠금을 쥔 쪽이 띄웠다 — '못 켰어'라고 하지 않는다
    how = "다시 켜서 이어서 하라고 했어" if ok else "다시 켜지 못했어 — 여기에 글을 쓰면 다시 켜져"
    mb._log(f"crash {ref}: 일하던 중 꺼짐 · {how}")
    try:
        dc = mb._dc(ms.load_config())
        dc.send_message(ch, CRASH_NOTICE.format(how=how))
    except Exception as exc:
        mb._log(f"crash {ref}: 알림 실패 {exc!r}")
        dc = None
    try:                                    # 알림이 안 갔어도 지금 지시 글에는 끊김 태그를 단다(이어지면 progress 가 진행중으로)
        tid = ms.current_post(Path(str(rec.get("stateDir") or "/nonexistent")))
        if tid:
            ms.set_post_state(dc or mb._dc(ms.load_config()), tid, "끊김")
    except Exception as exc:
        mb._log(f"crash {ref}: 끊김 태그 실패 {exc!r}")


def crash_tick(rows: list[dict[str, Any]], mem: dict[str, dict[str, Any]], now: float) -> None:
    """(2026-10-29) tmux 서버째 꺼져 ovation 방이 세 시간 꺼져 있었는데 아무도 몰랐다 — 일하던(작업 중·백그라운드) 방이
    marina 가 내리지 않았는데 사라지면 그 방에 알리고 다시 켜서 잇게 한다. 쉬던 방은 조용히 둔다(글이 오면 깨어난다).
    marina 가 내린 방(멈춤·재시작·쉼·rm)과 claude 가 스스로 끝난 방(notify-exit 가 따로 알린다)은 내림 표식으로 거른다.
    사람이 tmux 를 직접 죽인 것도 끊김으로 본다."""
    for ch in [c for c in mem if c not in {str(r["channelId"]) for r in rows}]:
        mem.pop(ch, None)                   # 지워진 방(리뷰 M4)
    resumed = 0
    for r in rows:
        ch = str(r["channelId"])
        if r.get("alive"):
            mem[ch] = {"at": now, "working": bool(r.get("busy") or r.get("bg"))}
            continue
        seen = mem.get(ch)
        if not seen:
            continue
        if not seen["working"]:
            mem.pop(ch, None)
            continue
        dead = seen.setdefault("dead", now)  # 유예는 처음 꺼진 걸 본 때부터 — 루프가 멈췄다 돌아와도 종료 알림이 표식을 남길 틈(리뷰 M1)
        if now - dead < CRASH_GRACE_S:
            continue
        rec = next((x for x in ms.load_sessions() if str(x.get("channelId") or "") == ch), None)
        if not rec or ms.tmux_down_at(str(rec.get("tmux") or "")) >= seen["at"] - 5:
            mem.pop(ch, None)
            continue
        if resumed >= CRASH_MAX_RESUME:
            continue                        # 다음 판에
        mem.pop(ch, None)
        resumed += 1
        _spawn_bg(lambda rec=rec, ref=str(r.get("ref") or ""), ch=ch: _crash_resume(rec, ref, ch, now))


def _bun() -> str:
    found = shutil.which("bun")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/bun", str(Path.home() / ".bun/bin/bun"), "/usr/local/bin/bun"):
        if os.access(cand, os.X_OK):
            return cand
    return ""


def bot_command(cfg: dict[str, Any]) -> dict[str, Any] | None:
    import marina_discord_bot as mb
    bun = _bun()
    if not bun:
        return None
    env = {k: v for k, v in os.environ.items() if k.startswith("MARINA_") or k in ("HOME", "USER", "LOGNAME", "SHELL", "LANG", "TMPDIR", "SSH_AUTH_SOCK")}
    env.update(PATH=f"{Path(bun).parent}:/usr/bin:/bin", DISCORD_BOT_TOKEN=ms.read_token(cfg),
               MARINA_GUILD=str(cfg["guildId"]), MARINA_PY=sys.executable, MARINA_BOT_PY=str(Path(mb.__file__).resolve()),
               MARINA_PARENT_PID=str(os.getpid()), **{ms.BOT_MARK: "1"})     # 자식(new-from-text 등)이 '데몬이 띄운다'를 알게
    try:        # 멘션 봇(@클로드·@코덱스·@제미나이) 토큰 — 있는 것만. bot.ts 가 자식에게는 안 물려준다
        import marina_mention
        tokens = marina_mention.available()
    except Exception:
        tokens = {}
    if tokens:
        env["MARINA_MENTION_TOKENS"] = "\n".join(f"{k}={v}" for k, v in sorted(tokens.items()))
    return {"argv": [bun, "bot.ts"], "cwd": str(mb.BOT_DIR), "env": env, "bun": bun}


def _plain(text: str) -> str:
    """Discord 에 그대로 보일 글 — 백틱(코드 블록 깨기)·멘션을 무력화."""
    return text.replace("`", "ʼ").replace("@", "@\u200b")


def new_from_text(project: str, user: str, text: str, channel: str, name: str = "형") -> str:
    """[🛠 새 작업 열기] 모달 제출: 글 한 덩이로 워크트리·채널·세션을 연다. 결과는 누른 사람에게 보일 한 줄.
    channel = 버튼이 눌린 채널(그 프로젝트 로비여야 한다)."""
    import marina_discord_bot as mb
    text = (text or "").strip()
    if not 1 <= len(text) <= 500:
        return "글은 1~500자로 적어 줘"
    try:
        cx = ms.load_config().get("codex")
        panel = cx.get("newPanel") if isinstance(cx, dict) else None
        panel = panel if isinstance(panel, dict) else {}
        if isinstance(cx, dict) and str(channel) in (str(panel.get("channelId")), str(cx.get("newChannelId"))):
            return _codex_new_from_text(project, user, text, name, panel)       # 코덱스 #새-작업 패널 — 로비 세션 없음
        lobby = next((s for s in ms.load_sessions() if s.get("project") == project and s.get("kind") == "dev-lobby"), None)
        if not lobby:
            return "이 프로젝트엔 로비가 없어"
        if str(lobby.get("channelId")) != str(channel):
            return "이 채널의 새 작업 패널이 아니야"
        cfg = ms.load_config()
        dc = mb._dc(cfg)
        if not mb._allowed(lobby, str(lobby.get("channelId")), user, dc):
            return "새 작업을 열 권한이 없어"
        return _open_new_task(project, text, name, dc, codex=False, user=user)
    except ms.SessionError as exc:
        return str(exc)[:1500]
    except Exception as exc:        # 예상 밖 오류의 원문은 Discord 에 안 보인다 — 로그에만
        mb._log(f"new-from-text {project} 실패: {exc!r}")
        return "못 열었어 — 마리나 로그를 확인해 줘"


def _open_new_task(project: str, text: str, name: str, dc: ms.Discord, codex: bool, user: str = "") -> str:
    who = (name or "형").strip() or "형"

    def first(ch: str) -> str:
        """채널이 생긴 뒤·세션이 뜨기 전에 📝 를 올려 그 메시지 ID 를 첫 지시에 넣는다(세션이 자기 채널을 알게)."""
        mid = ""
        try:
            mid = dc.post_message(ch, f"📝 {_plain(who)[:40]}: " + _plain(text)[:1800])
        except ms.SessionError:
            pass
        return ms.new_task_first_prompt(text, who, ch, mid, str(user))

    slug = ms.unique_slug(project, ms.suggest_slug(text))
    with ms.launch_env_scope(None):        # 새 세션도 사람의 환경(로그인 셸)으로 — 봇의 짧은 PATH 로 뜨지 않게
        extra = {"codex": True} if codex else {}     # 클로드 경로는 예전 호출 그대로
        r = ms.cmd_new(project, slug, ms.extract_base(project, text), start=False, title=ms.task_title(text), first=first, **extra)
    return f"열었어: <#{r['channelId']}>"


def _codex_new_from_text(project: str, user: str, text: str, name: str, panel: dict[str, Any]) -> str:
    """코덱스 #새-작업 패널의 모달 제출. 권한 = 그 프로젝트 allow(로비 세션이 없어 access.json 이 없다)."""
    import marina_discord_bot as mb
    cfg = ms.load_config()
    if project not in (panel.get("projects") or []) or not isinstance(cfg["projects"].get(project), dict):
        return "이 패널의 프로젝트가 아니야"
    dc = mb._dc(cfg)
    allow = [str(a) for a in cfg["projects"][project].get("allow") or []]
    if str(user) not in allow or str(user) == dc.me():
        return "새 작업을 열 권한이 없어"
    return _open_new_task(project, text, name, dc, codex=True, user=user)


PANEL_EVERY = 600.0


FORUM_ARCHIVE_EVERY = 600.0


def forum_archive_tick(last: float, now: float) -> float:
    """하루 지난 완료 글을 '완료' 보관 포럼으로 옮긴다(10분마다). 실패해도 데몬은 계속 — 새로 확인한 시각을 돌려준다."""
    import marina_discord_bot as mb
    if now - last < FORUM_ARCHIVE_EVERY:
        return last
    try:
        ms.move_done_posts()
    except Exception as exc:
        mb._log(f"forum archive 실패: {exc!r}")
    return now


def panel_tick(last: float, now: float) -> float:
    """로비마다 새 작업 패널을 보장(10분마다 + 봇이 뜰 때). 새로 확인한 시각을 돌려준다."""
    import marina_discord_bot as mb
    if now - last < PANEL_EVERY:
        return last
    for s in ms.load_sessions():
        if s.get("kind") == "dev-lobby":
            try:
                ms.ensure_new_panel(str(s.get("project")))
            except Exception as exc:
                mb._log(f"new panel {s.get('project')} 실패: {exc!r}")
    try:
        ms.ensure_codex_hub()
    except Exception as exc:
        mb._log(f"codex hub 실패: {exc!r}")
    return now
