"""봇의 슬래시 명령·계정 명령·권한 버튼·run_slash (marina_discord_bot 에서 뗌, 엔진 나누기 E6-5)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import json
import marina_discord_panes
import marina_discord_restart
import marina_engine
import marina_journal as mj
import marina_session as ms
import os
import re
import subprocess
import sys
import time
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_threads as mth


SLASH_MARK = "[Discord 슬래시] "


SLASH_COMMANDS = [   # 길드 명령(봇이 켜질 때 등록). 스킬 이름은 자동완성으로
    {"name": "compact", "description": "이 채널 세션 대화 압축(쉬는 순간 입력)", "type": 1},
    {"name": "model", "description": "모델 바꾸기", "type": 1, "options": [
        {"type": 3, "name": "name", "description": "opus · sonnet · haiku · fable …", "required": True, "autocomplete": True}]},
    {"name": "effort", "description": "생각 깊이 바꾸기", "type": 1, "options": [
        {"type": 3, "name": "level", "description": "단계", "required": True,
         "choices": [{"name": x, "value": x} for x in ("low", "medium", "high", "xhigh", "max")]}]},
    {"name": "stop", "description": "이 채널 세션 작업 멈춤(Esc)", "type": 1},
    {"name": "skill", "description": "스킬·명령 실행", "type": 1, "options": [
        {"type": 3, "name": "name", "description": "스킬 이름", "required": True, "autocomplete": True},
        {"type": 3, "name": "args", "description": "덧붙일 말", "required": False}]},
]


MODELS = ("opus", "sonnet", "haiku", "fable", "opusplan", "default")


def _claude_home() -> Path:
    return Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")


def list_skills(rec: dict[str, Any], query: str = "") -> list[str]:
    """그 세션에서 쓸 수 있는 스킬·명령 이름(사용자 · 설치된 플러그인 · 프로젝트). 자동완성 최대 25개."""
    home = _claude_home()
    names: set[str] = set()
    def scan(base: Path, prefix: str = "") -> None:
        for d in (base / "skills").glob("*/SKILL.md"):
            names.add(prefix + d.parent.name)
        for f in (base / "commands").glob("*.md"):
            names.add(prefix + f.stem)
    scan(home)
    try:
        installed = json.loads((home / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")).get("plugins") or {}
    except (OSError, ValueError, AttributeError):
        installed = {}
    for key, entries in installed.items():
        for e in entries if isinstance(entries, list) else []:
            if isinstance(e, dict) and e.get("installPath"):
                scan(Path(str(e["installPath"])), str(key).split("@", 1)[0] + ":")
    root = Path(str(rec.get("root") or "/nonexistent"))
    scan(root / ".claude")
    q = query.strip().lower()
    hits = sorted(n for n in names if q in n.lower())
    return sorted(hits, key=lambda n: (not n.lower().startswith(q), n))[:25]


def slash_commands() -> list[dict[str, Any]]:
    """등록할 길드 명령 — /account 선택지는 지금 있는 계정(새 토큰을 넣으면 봇이 다시 뜰 때 반영)."""
    return SLASH_COMMANDS + [{"name": "account", "description": "이 방 구독 계정 바꾸기(쉬는 순간 같은 대화로 다시 띄움)", "type": 1,
                              "options": [{"type": 3, "name": "name", "description": "계정", "required": True,
                                           "choices": [{"name": ms.account_label(n), "value": n} for n in ms.accounts()]},
                                          {"type": 3, "name": "args", "description": "어디에", "required": False,
                                           "choices": [{"name": "이 방", "value": "room"},
                                                       {"name": "이 프로젝트 전체(따로 안 정한 방이 다음에 뜰 때)", "value": "project"},
                                                       {"name": "기본값(따로 안 정한 방이 다음에 뜰 때)", "value": "default"}]}]}]


def _spawn_account_restart(ref: str) -> None:
    """계정 바꿈 재시작을 뒤에서 — 진행 중 턴만 최대 3분 기다리고 나머지는 강제(account_switch_restart)."""
    log = mst.marina_home() / "account-restart.log"
    with open(log, "a") as fh:
        subprocess.Popen([sys.executable, str(Path(ms.__file__).resolve()), "restart", ref, "--account-switch"],
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)


def account_cmd(rec: dict[str, Any], name: str, scope: str = "") -> str:
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        if scope == "project":
            ms.set_project_account(str(rec.get("project") or ""), name)
            return (f"🔑 {rec.get('project')} 프로젝트 계정 = {ms.account_label(name)} — 따로 정하지 않은 방이 다음에 뜰 때부터"
                    "(지금 떠 있는 방은 그대로, 바로 바꾸려면 그 방에서 /account)")
        if scope == "default":
            ms.set_default_account(name)
            return f"🔑 기본 계정 = {ms.account_label(name)} — 따로 정하지 않은 방이 다음에 깨어날 때부터(지금 떠 있는 방은 그대로)"
        ms.set_account(sd, name)
    except mst.SessionError as exc:
        return str(exc)
    if not ms.tmux_alive(str(rec.get("tmux") or "")):
        return f"🔑 이 방 계정 = {ms.account_label(name)} — 다음에 깨어날 때 {ms.account_label(name)} 로 떠"
    if ms.running_account(sd) == name:
        return f"🔑 이 방은 이미 {ms.account_label(name)} 로 떠 있어"
    if marina_discord_restart.restart_status():
        return (f"🔑 이 방 계정 = {ms.account_label(name)} — 그런데 다른 재시작 대기가 돌고 있어 지금은 못 걸어. "
                "그게 끝난 뒤 /account 를 한 번 더 쳐 줘(아니면 다음에 깨어날 때 바뀐다)")
    _spawn_account_restart(f"{rec.get('project')}/{rec.get('task')}")
    return (f"🔑 이 방 계정 = {ms.account_label(name)} — 지금 턴이 끝나길 최대 3분만 기다리고(셸·대기·에이전트는 안 기다려) 같은 대화로 다시 띄울게. "
            "바꾼 뒤 첫 턴은 캐시가 없어 문맥을 한 번 다시 읽어")


def slash(channel: str, user: str, name: str, value: str = "", args: str = "", message: str = "") -> str:
    """Discord 슬래시 명령. 기본 명령은 쉬는 순간 입력창에 그대로, 스킬은 '[Discord 슬래시]' 를 붙여(Claude 가 Skill 도구로)."""
    import marina_discord_input
    import marina_discord_bot as mb
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec or rec.get("kind") in mru.CHAT_KINDS:
        return "이 채널은 세션 명령을 안 받아"
    if not mb._allowed(rec, channel, user, mb._dc(ms.load_config())):
        return "쓸 권한이 없어"
    import marina_local_model as mlm
    if name == "model" and value.strip() in mlm.MODELS:
        return "젬마는 모도리 앱에서 골라 — 디스코드 명령으로는 못 바꿔"
    if name in ("model", "effort", "skill") and mlm.involved(rec):
        return "젬마 방에선 /model·/effort·/skill 을 못 써 — 모델은 모도리 앱에서 골라"
    if name == "account":
        if args.strip() in ("default", "project") and str(user) not in mb.owner_ids(ms.load_config()):
            return "기본·프로젝트 계정은 형만 바꿀 수 있어"
        return account_cmd(rec, value.strip(), args.strip())
    if not ms.tmux_alive(str(rec.get("tmux") or "")):
        return marina_discord_input.SLEEPING_TEXT
    if name == "stop":
        return marina_discord_input.interrupt(channel, user, "")
    if name == "skill":
        if value not in list_skills(rec, value):
            return f"없는 스킬이야: {value}"
        text = (SLASH_MARK + f"/{value} " + " ".join(args.split())[:1500]).strip()
    else:
        text = f"/{name}" + (f" {value.strip()}" if value.strip() else "")
        if not mth.slash_allowed(text):
            return "그 값은 못 넣어"
    # 보낸 명령을 채널에 남긴다 — 그 메시지에 ⚙️/🗜️ → 입력·실행 끝나면 ✅, 못 하면 ⚠️(실사용: 보냈는지 몰랐다)
    shown = text[len(SLASH_MARK):] if text.startswith(SLASH_MARK) else text
    mid = message                        # 봇이 공개로 남긴 명령 응답 — 거기에 ⚙️ → ✅/⚠️
    if not mid:
        try:
            mid = str(mb._dc(ms.load_config())._req("POST", f"/channels/{channel}/messages", {
                "content": f"⌨️ `{shown[:300]}` — 쉬는 순간 입력할게", "allowed_mentions": {"parse": []}}).get("id") or "")
        except mst.SessionError:
            mid = ""
    mb._spawn_type(str(rec.get("tmux") or ""), text, str(channel), mid)
    return f"⌨️ `{shown[:300]}` — 쉬는 순간 입력할게"


def perm(channel: str, user: str, token: str, allow: bool, pick: int = 0, verified: bool = False) -> str:
    """권한 요청 [허용]/[거부] — 기다리는 훅이 읽어 결정한다. 먼저 누른 것만(O_EXCL, 리뷰 I1).
    허용 목록이 빈 채널(역할로 보이는 누구나)은 승인 못 한다 — 메시지와 달리 실행 권한이다(리뷰 I6)."""
    import marina_discord_bot as mb
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec or not re.fullmatch(r"[0-9a-f]{12}", token or ""):
        return "모르는 요청이야"
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        allow_from = json.loads((sd / "access.json").read_text(encoding="utf-8"))["groups"][str(channel)].get("allowFrom") or []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        allow_from = []
    if not verified and (not allow_from or not mb._allowed(rec, channel, user, mj.quick(mb._dc(ms.load_config()), channel))):
        return "누를 권한이 없어"
    if pick:                                          # 번호 선택창 버튼(menu-*.json) — 같은 권한 확인을 거친 뒤 화면을 다시 보고 친다
        try:
            md = json.loads((sd / f"menu-{token}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "이미 끝났거나 없는 요청이야"
        return marina_discord_panes._menu_answer(rec, sd, token, md, pick) if isinstance(md, dict) else "이미 끝났거나 없는 요청이야"
    if not (sd / f"perm-{token}.json").exists():
        return "이미 끝났거나 없는 요청이야"
    try:
        pd = json.loads((sd / f"perm-{token}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pd = {}
    if isinstance(pd, dict) and pd.get("pane"):       # 화면 권한 창 — 기다리는 훅이 없다, 여기서 친다(리뷰 I8: 선점 전에 판정)
        return marina_discord_panes._pane_answer(rec, sd, token, pd, allow)
    try:
        fd = os.open(str(sd / f"perm-{token}.answer"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return "이미 결정됐어"
    except OSError:
        return "이미 끝났거나 없는 요청이야"
    with os.fdopen(fd, "w") as fh:
        fh.write("allow" if allow else "deny")
    mj.perm_close(token, "허용" if allow else "거부")
    return "허용했어" if allow else "거부했어"


def clear_perms(sd: Path, channel: str) -> None:
    """멈춤(🛑) 등으로 기다리던 권한 요청이 끝났다 — 버튼과 기록을 정리(리뷰 I2)."""
    import marina_discord_bot as mb
    dc = None
    for f in sd.glob("perm-*.json"):
        mj.perm_close(f.stem[5:])
        try:
            msg = str(json.loads(f.read_text(encoding="utf-8")).get("msg") or "")
        except (OSError, ValueError):
            msg = ""
        msg = mj.post_id(msg or "L", f"perm:{f.stem[5:]}")
        for x in (f, f.with_suffix(".answer")):
            try:
                x.unlink()
            except OSError:
                pass
        if msg:
            dc = dc or mj.quick(mb._dc(ms.load_config()), channel)
            try:
                dc._req("PATCH", f"/channels/{channel}/messages/{msg}", {"components": []})
            except mst.SessionError:
                pass


def run_slash(tmux: str, cmd: str, channel: str, mid: str, poll: float = 2.0, settle: float = 3.0,
              timeout: float = 1800.0, return_after_type: bool = False, busy_after: float = 0.0,
              guard: "Callable[[], bool] | None" = None, free_while_waiting: bool = False) -> bool:
    """Discord 로 온 /compact·/model X·/effort X: 세션이 쉬고 입력창이 정말 비었을 때만 직접 친다(허용 목록은 훅이 거른다).
    권한·선택 창이 떠 있으면 Enter 가 '승인'이 되므로 치지 않는다(리뷰 I1). 대기자끼리는 잠금으로 하나씩(리뷰 I6).
    🗜️/⚙️ → 끝나면 ✅, 못 하면 ⚠️ — 어떤 길로 끝나도 표시가 남지 않게(리뷰 I4).
    busy_after>0(room-send 글): 그만큼 기다려도 안 쉬면 바빠도 빈 입력창에 친다 — 클로드는 일하는 중 친 글을 대기열로 받아 다음 틈에 읽는다.
    free_while_waiting(모도리 압축): 잠금은 화면을 보고 치는 동안만 쥔다 — 기다리는 동안에도 그 방에 글이 들어가게.
    쉬길 30분 기다리다 버리면 긴 서브에이전트를 돌리는 방엔 메인 방 지시가 영영 안 들어간다(2026-11-04 image-admin-assets 10건 유실)."""
    import marina_discord_bot as mb
    import fcntl
    emoji, ok, lockf = mth.slash_emoji(cmd), False, None
    dc = None
    try:
        dc = mb._dc(ms.load_config()) if mid else None
        if dc is not None:
            try:
                dc.add_reaction(channel, mid, emoji)
            except mst.SessionError:
                pass
        end = time.time() + timeout
        rec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(channel)), {})
        sd = Path(str(rec.get("stateDir") or mst.marina_home()))
        lockf = open(sd / "slash.lock", "w")
        eng = marina_engine.engine_of(rec)        # 화면·입력창 판정은 방 엔진 것

        def take() -> bool:
            while True:
                try:
                    fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return True
                except OSError:
                    if time.time() > end:
                        return False
                    time.sleep(poll)

        def rest() -> None:
            if free_while_waiting:
                fcntl.flock(lockf, fcntl.LOCK_UN)

        if not take():
            return False
        time.sleep(settle)                   # Claude 가 '실행할게' 답하고 턴을 끝낼 틈
        typed, waited_from = False, time.time()
        while time.time() < end:
            alive, busy = mb._room_busy({**rec, "tmux": tmux})       # 넘겨받은 tmux 로 본다(rec 가 {} 일 수 있다 — 클로드 길)
            if not alive:
                return False
            ms.tmux_leave_mode(tmux)
            if busy and busy_after > 0 and time.time() - waited_from >= busy_after:
                busy = False                 # 빈 입력창(❯ 뒤 공백 — 권한·선택 창 '❯ 1. Yes' 는 아님)에만 친다
            if not busy and eng.input_empty(tmux):
                if guard is not None and not guard():
                    mb._log(f"type {tmux}: 정할 때와 달라져 포기 {cmd[:40]!r}")
                    return False             # 치기 직전 마지막 확인(사람이 말했거나 터미널로 봄)
                ms._tmux("send-keys", "-t", tmux, "-l", cmd)
                # 글과 Enter 가 한꺼번에 들어가면 붙여넣기로 보고 Enter 를 줄바꿈으로 먹는다(실사용: '입력함' 인데 안 보내짐)
                time.sleep(float(os.environ.get("MARINA_ENTER_DELAY") or 0.6))
                ms._tmux("send-keys", "-t", tmux, "Enter")
                typed = True
                time.sleep(1.5)
                after = ms._tmux("capture-pane", "-p", *eng.CAPTURE_ARGS, "-t", tmux).stdout or ""
                for _ in range(3):                       # Enter 가 붙여넣기 줄바꿈으로 먹히면 글이 입력창에 남는다 — 남아 있는 동안 Enter 를 다시(최대 3번)
                    if eng.input_holds_text(after, cmd) is not True:
                        break
                    ms._tmux("send-keys", "-t", tmux, "Enter")
                    mb._log(f"type {tmux}: 입력창에 남아 Enter 다시")
                    time.sleep(1.5)
                    after = ms._tmux("capture-pane", "-p", "-e", "-t", tmux).stdout or ""
                mb._log(f"type {tmux}: 입력함 {cmd[:60]!r} · 화면 끝: "
                     f"{' | '.join(mb._ANSI.sub('', after).rstrip().splitlines()[-6:])[:400]!r}")
                if return_after_type:            # room-send: 상대 턴이 끝나길 기다리면 보낸 방의 도구 호출이 그동안 묶인다
                    ok = True
                    return True
                break
            rest()
            time.sleep(poll)
            if free_while_waiting and not take():
                break
        if not typed:
            mb._log(f"type {tmux}: 못 침(쉬는 순간이 안 옴) {cmd[:60]!r}")
            return False
        rest()
        seen, start = False, time.time()
        while time.time() < end:             # 명령이 돌기 시작했다가(짧으면 못 볼 수도) 끝날 때까지
            time.sleep(poll)
            alive, busy = mb._room_busy({**rec, "tmux": tmux})       # 넘겨받은 tmux 로 본다(rec 가 {} 일 수 있다 — 클로드 길)
            if not alive:
                return typed
            seen = seen or busy
            if not busy and (seen or time.time() - start > 10 * poll):
                ok = True
                break
        return typed          # 친 것까지가 성공 — 그 턴이 길어 끝을 못 봐도 입력은 들어갔다(리뷰 C1)
    finally:
        if dc is not None:
            for fn, e in ((dc.remove_reaction, emoji), (dc.add_reaction, "✅" if ok else "⚠️")):
                try:
                    fn(channel, mid, e)
                except mst.SessionError:
                    pass
        if lockf:
            lockf.close()
        mb.mark_dirty()
