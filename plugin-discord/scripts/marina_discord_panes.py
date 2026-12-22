"""창 권한·선택창·코덱스 오류·방 반송 — 터미널 창에 뜬 걸 Discord 카드로 올리고 답을 창에 넣는다(marina_discord_bot 에서 뗌)"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import hashlib
import json
import marina_engine
import marina_engine_claude
import marina_journal as mj
import marina_session as ms
import os
import re
import threading
import time
import unicodedata
import uuid


_YES = re.compile(r"^\s*❯\s*1\.\s*Yes\s*$")


_NO = re.compile(r"^\s*[23]\.\s*No\s*$")


PANE_PERM_TTL = 600.0


_COUNTDOWN = re.compile(r"\bin \d+:\d{2}\b")


def _cut_side_panel(lines: "list[str]") -> "list[str]":
    """오른쪽 패널(diff 등)이 열려 있으면 줄마다 같은 화면 칸에 '│' 가 서고 그 뒤에 패널 글자가 붙는다 — 그 칸부터 뗀다.
    칸은 글자 수가 아니라 화면 폭으로 센다(한글은 두 칸). 줄 절반 넘게 같은 칸(20칸 뒤)에 │ 가 있어야 패널로 본다(실사용 11-23)."""
    def cols(l: str) -> "list[tuple[int, int]]":
        out, w = [], 0
        for i, c in enumerate(l):
            if c == "│":
                out.append((w, i))
            w += 2 if unicodedata.east_asian_width(c) in "WF" else 1
        return out
    per = [cols(l) for l in lines]
    seen: dict[int, int] = {}
    for p in per:
        for w in {w for w, _ in p if w >= 20}:
            seen[w] = seen.get(w, 0) + 1
    filled = sum(1 for l in lines if l.strip())
    col = min((w for w, n in seen.items() if n * 2 > filled), default=-1)
    if col < 0:
        return lines
    return [next((l[:i] for w, i in p if w == col), l) for l, p in zip(lines, per)]


def _pane_prompt(name: str) -> "tuple[str, list[str], str, bool] | None | bool":
    """화면 아래 권한 창 → (서명, 머리말, 명령 앞부분, 누를 수 있나). 창이 없으면 None, 화면을 못 읽으면 False(판단 보류 — 리뷰 I7).
    머리말 = 질문 위로 구분선(─)까지의 설명 줄. 서명은 머리말~선택지 끝까지(다른 창·다른 선택지면 달라진다).
    누를 수 있음 = 1번이 정확히 '❯ 1. Yes', 끝이 'No' 인 2·3지선다 — 그 밖의 창(폴더 신뢰 등)엔 Enter 를 안 친다(리뷰 C1)."""
    import marina_discord_bot as mb
    if not name or not ms.tmux_alive(name):
        return None
    r = ms._tmux("capture-pane", "-p", "-t", f"={name}:")
    if r.returncode != 0:
        return False
    # 줄 끝 테두리(│)는 떼고 본다 — heredoc 경고 창은 줄마다 붙어 점선이 제목에 나오고 '2. No │' 라 버튼도 안 달렸다(실사용 11-19)
    lines = [l.rstrip().rstrip("│").rstrip() for l in _cut_side_panel((r.stdout or "").rstrip().splitlines()[-20:])]
    q = max((i for i, l in enumerate(lines) if "Do you want to " in l), default=-1)
    if q < 0 or not any(marina_engine_claude._PERM.match(l) for l in lines[q:]):
        return None
    head: list[str] = []
    expl: list[str] = []
    cmd = ""
    top = q
    # 점선(╌) 아래 '│ ' 줄은 명령이 아니라 경고 설명이다 — 점선 위가 명령 상자
    dash = next((i for i in range(q - 1, max(-1, q - 16), -1)
                 if lines[i].strip() and set(lines[i].strip()) <= set("╌┄")), -1)
    for i in range(q - 1, max(-1, q - 16), -1):
        t = lines[i].strip()
        top = i
        if t and set(t) <= set("─━"):
            break
        if t.startswith("│") and dash >= 0 and i > dash:
            if t.lstrip("│ ").strip():
                expl.append(t.lstrip("│ ").strip())
            continue
        if t.startswith("│"):
            cmd = t.lstrip("│ ").strip() or cmd       # 위로 올라가며 — 마지막에 남는 게 첫 줄
            continue
        if not t or set(t) <= set("╌┄-") or "automatically block this request" in t:      # 초읽기 줄 — 설명이 아니다
            continue
        head.append(t[:100])
    opts = [l for l in lines[q + 1:] if re.match(r"^\s*(❯\s*)?\d+\.", l)]
    # 2지선다(Yes/No) 또는 3지선다(Yes / Yes, and don't ask again… / No) — 어느 쪽이든 1번 평범한 Yes 에서 Enter = 이번 한 번
    ok = len(opts) in (2, 3) and bool(_YES.match(opts[0])) and bool(_NO.match(opts[-1]))
    # 초읽기(… block this request in 0:55)는 매초 바뀐다 — 서명에 넣으면 카드를 계속 새로 올리고 버튼도 안 먹는다(실사용 10-30)
    stable = [_COUNTDOWN.sub("", l) for l in lines[top:]]
    sig = hashlib.sha1("\n".join(stable).encode("utf-8", "replace")).hexdigest()[:16]
    shown = list(reversed(head))[-3:] + ([" ".join(reversed(expl))[:200]] if expl else [])
    return sig, shown, mb._clean(cmd)[:80], ok


def _perm_entries(sd: Path) -> "list[tuple[Path, dict[str, Any]]]":
    out = []
    for f in sd.glob("perm-*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            out.append((f, d))
    return out


def _pane_perm_close(f: Path, d: dict[str, Any], channel: str, note: str) -> None:
    import marina_discord_bot as mb
    for x in (f, f.with_suffix(".answer")):
        try:
            x.unlink()
        except OSError:
            pass
    mj.perm_close(str(d.get("token") or ""), "허용" if note.startswith("✅") else "거부" if note.startswith("⛔") else "")
    msg = mj.post_id(d.get("msg") or "L", f"perm:{d.get('token')}")      # 통이 늦게 올린 카드
    if msg:
        try:
            mj.quick(mb._dc(ms.load_config()), channel)._req("PATCH", f"/channels/{channel}/messages/{msg}",
                                       {"content": str(d.get("title") or "🔐 권한 요청") + f"\n-# {note}", "components": []})
        except ms.SessionError:
            pass


def pane_perm_tick(names: "set[str] | None" = None) -> None:
    """터미널 권한 창(서브에이전트 것은 훅 버튼이 안 온다) → 채널에 [허용][거부]. 풀리면 버튼을 거둔다(실사용 2026-10-04)."""
    import marina_discord_bot as mb
    for rec in ms.load_sessions():
        try:
            _pane_perm_one(rec, names)
        except Exception as exc:                      # 한 세션 오류가 나머지를 막지 않게(리뷰 I9)
            mb._log(f"pane_perm {rec.get('tmux')}: {exc!r}")


def _pane_perm_one(rec: dict[str, Any], names: "set[str] | None") -> None:
    import marina_discord_bot as mb
    name, ch = str(rec.get("tmux") or ""), str(rec.get("channelId") or "")
    if not ch or not rec.get("stateDir") or (names is not None and name not in names):
        return
    sd = Path(str(rec["stateDir"]))
    got = _pane_prompt(name)
    if got is False:
        return
    entries = _perm_entries(sd)
    mine = [(f, d) for f, d in entries if d.get("pane")]
    same = [(f, d) for f, d in mine if got and d.get("sig") == got[0] and d.get("msg")]
    if same:
        _pane_perm_nudge(rec, *same[0])
        return
    for f, d in mine:
        _pane_perm_close(f, d, ch, "터미널에서 처리됨" if not got else "창이 바뀜")
    if not got or any(not d.get("pane") for _, d in entries):     # 훅이 이미 버튼을 올린 요청(본 세션)
        return
    sig, head, cmd, ok = got
    token = uuid.uuid4().hex[:12]
    title = "🔐 **권한 창에서 멈춤** — " + (" · ".join(head) or "터미널 확인 필요") + (f"\n`{cmd}`" if cmd else "")
    tail = ("\n-# 누르면 터미널에 Yes(Enter)/취소(Esc)를 대신 쳐" if ok
            else "\n-# 평범한 Yes/No 창이 아니라 버튼을 안 달았어 — 터미널에서 골라 줘")
    body: dict[str, Any] = {"content": title + tail, "allowed_mentions": {"parse": []}}
    if ok:
        body["components"] = [{"type": 1, "components": [
            {"type": 2, "style": 3, "label": "한 번만 허용", "custom_id": f"mperm:a:{ch}:{token}"},
            {"type": 2, "style": 4, "label": "거부", "custom_id": f"mperm:d:{ch}:{token}"}]}]
    try:
        if mj.backlog(ch):                            # 앞 줄이 밀려 있다 — 줄만 적고 통이 순서대로 올린다
            raise ms.SessionError("backlog")
        msg = str(mj.quick(mb._dc(ms.load_config()), ch)._req("POST", f"/channels/{ch}/messages", (
            dict(body, nonce=f"p{token}", enforce_nonce=True) if mj.enabled(ch) else body)).get("id") or "")
    except ms.SessionError:
        if not mj.enabled(ch):
            return                                    # 파일을 안 남겨 다음 판에 다시 올린다(리뷰 I6)
        msg = mj.local_id()
    if msg:
        ms._write_json(sd / f"perm-{token}.json", {"token": token, "msg": msg, "pane": True, "sig": sig, "ok": ok,
                                                    "title": title, "at": time.time()})
        line = mj.perm_open(ch, token, title, str(rec.get("sessionId") or ""), ("허용", "거부") if ok else ())
        if line is None and mj.is_local(msg):         # 기록도 안 됐으면 다음 판에 다시
            (sd / f"perm-{token}.json").unlink(missing_ok=True)
        if mj.is_local(msg):
            mj.retry(line)
        else:
            mj.sent(line, msg)


PANE_PERM_NUDGE = 600.0     # 권한 창이 이만큼 안 풀리면 형을 한 번 부른다 — 카드만으론 몇 시간 몰랐다(실사용 11-19)


def _pane_perm_nudge(rec: dict[str, Any], f: Path, d: dict[str, Any]) -> None:
    import marina_discord_bot as mb
    if d.get("nudged") or time.time() - float(d.get("at") or 0) < PANE_PERM_NUDGE:
        return
    pc = (ms.load_config().get("projects") or {}).get(str(rec.get("project") or "")) or {}
    users = [str(u) for u in (pc.get("allow") or []) if str(u)] if isinstance(pc, dict) else []
    ch = str(rec.get("channelId") or "")
    mins = int((time.time() - float(d.get("at") or 0)) // 60)
    body = {"content": " ".join(f"<@{u}>" for u in users) + f" 🔐 {mins}분째 권한 창에서 멈춰 있어 — 위 카드 버튼이나 터미널에서 풀어 줘",
            "allowed_mentions": {"parse": [], "users": users}}
    try:
        mb._dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", body)
    except ms.SessionError:
        return                                        # 다음 판에 다시
    ms._write_json(f, dict(d, nudged=True))


PANE_ASK_GRACE = 45.0       # 질문 훅이 카드를 올릴 틈 — 그 뒤에도 없으면 봇이 대신 올린다


PANE_MENU_ALERT = 180.0     # 모르는 선택창은 사람이 터미널을 보고 있을 수 있어 좀 더 기다린 뒤 알린다


_MENU_MARK = re.compile(r"Enter to (select|confirm)|Esc to cancel", re.I)     # 2.1.353 부터 소문자(12-21)


_MENU_SEEN: dict[str, dict[str, Any]] = {}      # tmux 이름 → {"since": 처음 본 시각, "done": 이번 창은 처리함}


_MENU_OPT = re.compile(r"^\s*([❯›])?\s*(\d{1,2})\.\s+(\S.*?)\s*$")


def _menu_parse(box: "list[str]") -> "tuple[str, str, list[str], int] | None":
    """마지막 구분선 아래 번호 선택창 → (서명, 질문 줄, 선택지 글자들, 커서 번호). 1부터 이어지는 2~9개 목록이 아니면, 커서(❯)가
    없으면 None. 질문 줄·선택지 글자만 뽑는다(화면 원문은 비밀이 있을 수 있어 밖으로 안 낸다)."""
    import marina_discord_bot as mb
    opts: list[str] = []
    cur = first = 0
    for i, l in enumerate(box):
        m = _MENU_OPT.match(l)
        if not m or int(m.group(2)) != len(opts) + 1:
            continue
        if not opts:
            first = i
        opts.append(mb._clean(m.group(3))[:60])
        if m.group(1):
            cur = len(opts)
    if not 2 <= len(opts) <= 9 or not cur:
        return None
    above = next((t.strip() for t in reversed(box[:first]) if t.strip() and not set(t.strip()) <= set("─━╌┄-")), "")
    q = mb._clean(above)[:200] if above.endswith(("?", "？")) else ""      # 질문(?) 줄만 — 아니면 그 위 화면 줄(비밀 가능)은 안 가져간다
    sig = hashlib.sha1(("\n".join([q] + opts)).encode("utf-8", "replace")).hexdigest()[:16]
    return sig, q, opts, cur


def _menu_files(sd: Path) -> "list[tuple[Path, dict[str, Any]]]":
    out = []
    for f in sd.glob("menu-*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(d, dict):
            out.append((f, d))
    return out


def _menu_close(sd: Path, ch: str, note: str, keep_sig: str = "") -> None:
    """떠 있던 선택 버튼을 거둔다(keep_sig 와 같은 창의 것은 둔다)."""
    import marina_discord_bot as mb
    for f, d in _menu_files(sd):
        if keep_sig and d.get("sig") == keep_sig:
            continue
        for x in (f, f.with_suffix(".answer")):
            try:
                x.unlink()
            except OSError:
                pass
        if d.get("msg"):
            try:
                mb._dc(ms.load_config())._req("PATCH", f"/channels/{ch}/messages/{d['msg']}",
                                           {"content": str(d.get("title") or "⏸ 터미널 선택창") + f"\n-# {note}", "components": []})
            except ms.SessionError:
                pass


def _menu_post(sd: Path, ch: str, menu: "tuple[str, str, list[str], int]") -> bool:
    import marina_discord_bot as mb
    sig, q, opts, _ = menu
    token = uuid.uuid4().hex[:12]
    title = "⏸ **터미널 선택창에서 멈춤** — " + (q or "선택 필요")
    rows = [[{"type": 2, "style": 1, "label": f"{i}. {o}"[:80], "custom_id": f"mperm:{i}:{ch}:{token}"}
             for i, o in enumerate(opts[s:s + 5], s + 1)] for s in range(0, len(opts), 5)]
    body = {"content": title + "\n-# 누르면 터미널에서 그 번호를 대신 골라 줘",
            "components": [{"type": 1, "components": r} for r in rows], "allowed_mentions": {"parse": []}}
    try:
        msg = str(mb._dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", body).get("id") or "")
    except ms.SessionError:
        return False
    if msg:
        ms._write_json(sd / f"menu-{token}.json", {"token": token, "msg": msg, "sig": sig, "n": len(opts),
                                                    "title": title, "at": time.time()})
    return True


def _menu_answer(rec: dict[str, Any], sd: Path, token: str, d: dict[str, Any], pick: int) -> str:
    f = sd / f"menu-{token}.json"
    ch, name = str(rec.get("channelId")), str(rec.get("tmux") or "")
    if not 1 <= pick <= int(d.get("n") or 0):
        return "없는 번호야"
    try:                                              # 두 번 눌러도 한 번만 친다
        os.close(os.open(str(f.with_suffix(".answer")), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        return "이미 결정됐어"
    got = None
    if name and ms.tmux_alive(name):
        r = ms._tmux("capture-pane", "-p", "-t", f"={name}:")
        lines = (r.stdout or "").rstrip().splitlines()[-30:] if r.returncode == 0 else []
        sep = max((i for i, l in enumerate(lines) if (t := l.strip()) and set(t) <= set("─━")), default=-1)
        got = _menu_parse(lines[sep + 1:])
    if not got or got[0] != d.get("sig"):
        _menu_close(sd, ch, "화면이 바뀌어서 안 눌렀어")
        return "화면이 바뀌어서 안 눌렀어 — 지금 창이 있으면 새 버튼이 와"
    ms.tmux_leave_mode(name)
    steps = pick - got[3]
    for k in ["Down"] * steps + ["Up"] * -steps + ["Enter"]:
        if ms._tmux("send-keys", "-t", f"={name}:", k).returncode != 0:
            return "터미널에 못 쳤어 — 터미널에서 직접 골라 줘"
    _menu_close(sd, ch, f"✅ {pick}번을 골랐어: {got[2][pick - 1]}")
    return f"{pick}번을 골랐어"


def pane_ask_tick(names: "set[str] | None" = None, now: "float | None" = None) -> None:
    """(실사용 2026-10-23) 질문 훅이 과부하로 시간초과에 죽어 버튼이 안 가고 ovation 이 3시간 선택창에서 멈췄다.
    화면에 선택창이 떠 있는데 질문 카드가 없으면: 답 안 된 AskUserQuestion 이면 카드를 대신 올리고, 모르는 창이면 알린다."""
    import marina_discord_bot as mb
    now = time.time() if now is None else now
    for rec in ms.load_sessions():
        try:
            _pane_ask_one(rec, names, now)
        except Exception as exc:                      # 한 세션 오류가 나머지를 막지 않게
            mb._log(f"pane_ask {rec.get('tmux')}: {exc!r}")


def _pane_ask_one(rec: dict[str, Any], names: "set[str] | None", now: float) -> None:
    import marina_discord_bot as mb
    import marina_discord_ask as ask
    name, ch = str(rec.get("tmux") or ""), str(rec.get("channelId") or "")
    if not name or not ch or not rec.get("stateDir") or not marina_engine.engine_of(rec).WATCHES_PANE or (names is not None and name not in names):
        return
    sd = Path(str(rec["stateDir"]))
    if not ms.tmux_alive(name):
        _MENU_SEEN.pop(name, None)
        _menu_close(sd, ch, "방이 꺼져서 거뒀어")
        return
    r = ms._tmux("capture-pane", "-p", "-t", f"={name}:")
    if r.returncode != 0:
        return
    lines = (r.stdout or "").rstrip().splitlines()[-30:]
    sep = max((i for i, l in enumerate(lines) if (t := l.strip()) and set(t) <= set("─━")), default=-1)
    box = lines[sep + 1:]                             # 마지막 구분선 아래 = 지금 떠 있는 창(위의 지난 출력은 안 본다, 리뷰 I4)
    if not _MENU_MARK.search("\n".join(lines[-4:])) or "Do you want to " in "\n".join(box[-12:]):   # 권한 창은 pane_perm 몫
        _MENU_SEEN.pop(name, None)
        _menu_close(sd, ch, "터미널에서 처리됨")
        st = ask._load(sd)
        if st and not ask.hook_alive(st):
            ask.done(sd, ch, "지나간 질문")           # 터미널 Esc 취소는 PostToolUse 가 안 온다 — 남은 question.json 이 핑·압축을 계속 막지 않게
        return
    screen = "\n".join(lines)
    sig = hashlib.sha1("\n".join(l for l in box if not l.lstrip().startswith(("❯", "›"))).encode("utf-8", "replace")).hexdigest()[:16]
    seen = _MENU_SEEN.get(name)
    if not seen or seen["sig"] != sig:                # 다른 창이 이어서 떴으면 처음부터 다시 센다(리뷰 I3)
        seen = _MENU_SEEN[name] = {"since": now, "done": False, "sig": sig}
    menu = _menu_parse(box)
    _menu_close(sd, ch, "창이 바뀜", keep_sig=menu[0] if menu else "")
    if seen["done"] or now - seen["since"] < PANE_ASK_GRACE:
        return
    st = ask._load(sd)
    if st:
        if ask.hook_alive(st):
            return                                    # 질문 훅이 Discord 답을 기다리는 중 — 그 카드를 지우지 않는다
        if st["questions"] and ask._question_visible(screen, st["questions"][0]):
            return                                    # 훅 카드가 이 질문을 맡고 있다
        ask.done(sd, ch, "지나간 질문")               # 끝 훅까지 죽어 남은 지난 카드 — 새 창을 막지 않게(리뷰 I2)
    waited = now - seen["since"]
    q = None if rec.get("kind") in ms.CHAT_KINDS else ask.pending_input(mb._session_transcript(rec))
    if q and q.get("questions") and ask._question_visible(screen, q["questions"][0]):
        ask.post_question(str(sd), ch, q, started=time.time())     # 방금 걷은 지난 카드의 done 시각보다 뒤
        seen["done"] = True
        mb._log(f"pane_ask {name}: 훅이 못 올린 질문 카드를 대신 올림")
        return
    if menu:                                          # 번호 선택창이면 버튼으로 — 화면 원문 없이 질문 줄·선택지만
        if any(d.get("sig") == menu[0] and d.get("msg") for _, d in _menu_files(sd)) or _menu_post(sd, ch, menu):   # 앞엣것=재시작 뒤 중복 방지
            seen["done"] = True
        return
    if waited < PANE_MENU_ALERT:
        return
    head = f"⏸ **터미널 선택창에서 {int(waited // 60)}분째 멈춤** — 터미널에서 골라 줘"
    if rec.get("kind") not in ms.CHAT_KINDS:          # 채팅방(다른 사람이 있는 방)엔 화면을 붙이지 않는다
        tail = "\n".join(mb._clean(l)[:120] for l in lines[-12:] if l.strip()).replace("```", "\'\'\'")
        head += f"\n```\n{tail[:1500]}\n```"
    try:
        mb._dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", {"content": head, "allowed_mentions": {"parse": []}})
    except ms.SessionError:
        return                                        # 다음 판에 다시
    seen["done"] = True


CODEX_ERR_MAX_AGE = 6 * 3600     # 이보다 오래된 오류는 알리지 않는다(배포 직후 지난 기록을 쏟지 않게)


CODEX_ERR_FILE = "codex-turn-error.json"


_CODEX_ERR_MTIME: dict[str, float] = {}


def codex_error_tick(now: "float | None" = None) -> None:
    """(형 2026-10-28) 코덱스 주간 한도가 바닥나 방들이 형 메시지마다 429 로 튕겼는데 Discord 엔 아무것도 안 갔다.
    코덱스 턴이 오류로 끝나면 그 턴을 연 메시지에 답을 단다 — 한도면 사용률·리셋 시각. 턴마다 한 번."""
    import marina_discord_bot as mb
    now = time.time() if now is None else now
    for rec in ms.load_sessions():
        if not marina_engine.engine_by_name("codex").is_room(rec) or not rec.get("channelId") or not rec.get("stateDir"):
            continue
        try:
            _codex_error_one(rec, now)
        except Exception as exc:
            mb._log(f"codex_error {rec.get('tmux')}: {exc!r}")


def _codex_error_one(rec: dict[str, Any], now: float) -> None:
    import marina_discord_bot as mb
    import marina_codex
    ro = mb._session_transcript(rec)
    if not ro:
        return
    try:
        mt = ro.stat().st_mtime
    except OSError:
        return
    if _CODEX_ERR_MTIME.get(str(ro)) == mt:            # 기록이 안 바뀌었으면 다시 안 읽는다
        return
    err = marina_codex.last_turn_error(ro)
    _CODEX_ERR_MTIME[str(ro)] = mt
    sd, ch = Path(str(rec["stateDir"])), str(rec["channelId"])
    if not err or now - err["at"] > CODEX_ERR_MAX_AGE:
        return
    key = err["turn"] or f"{ro}:{err['at']}"           # fork 해도 turn_id 는 그대로(리뷰 I1)
    try:
        if json.loads((sd / CODEX_ERR_FILE).read_text()).get("key") == key:
            return
    except (OSError, ValueError, AttributeError):
        pass
    if err["limit"]:
        text = "⚠️ **코덱스 한도 초과로 답을 못 했어(429)**"
        try:
            wins = marina_engine.engine_of(rec).usage_windows(str(rec.get("codexAccount") or ""))
        except Exception:
            wins = []
        parts = []
        for w in wins:
            s = f"{w['label']} {round(float(w['usedPercent']))}%"
            if isinstance(w.get("resetsAt"), (int, float)):
                t = time.localtime(w["resetsAt"])
                s += f" · 리셋 {t.tm_mon}/{t.tm_mday}({'월화수목금토일'[t.tm_wday]}) {t.tm_hour:02d}:{t.tm_min:02d}"
            parts.append(s)
        if parts:
            text += " — " + ", ".join(parts)
        text += "\n풀릴 때까지 이 방은 답을 못 해. 급하면 다른 계정으로 바꾸거나 클로드 방에서 이어 가."
    else:
        text = f"⚠️ **코덱스가 오류로 답을 못 했어** — `{mb._clean(err['error'])[:300].replace('`', chr(39))}`\n다시 보내면 새로 해 봐."
    body: dict[str, Any] = {"content": text, "allowed_mentions": {"parse": []}}
    if err["mid"] and err["chat"] == ch:
        body["message_reference"] = {"message_id": err["mid"], "fail_if_not_exists": False}
    try:
        mb._dc(ms.load_config())._req("POST", f"/channels/{ch}/messages", body)
    except ms.DiscordError as exc:                     # 채널이 없거나 권한이 없으면 다시 해도 같다 — 이 턴은 포기(리뷰 I3)
        mb._log(f"codex_error {rec.get('tmux')}: 알림 거절 {exc!r}")
    except ms.SessionError:
        _CODEX_ERR_MTIME.pop(str(ro), None)            # 연결 실패는 다음 판에 다시
        return
    ms._write_json(sd / CODEX_ERR_FILE, {"key": key, "at": now})
    mb._log(f"codex_error {rec.get('tmux')}: 오류 턴 알림 ({err['error'][:60]})")
    me = f"{rec.get('project')}/{rec.get('task')}"
    why = "코덱스 한도 초과(429)" if err["limit"] else f"오류({mb._clean(err['error'])[:80]})"
    for room in err.get("rooms") or []:             # (형 2026-10-28) 보낸 방은 '전달했어'만 알고 기다렸다 — 못 받았다고 돌려준다
        _room_bounce(room, me, why, err["texts"].get(room, ""))


_BOUNCE_LOCK = threading.Lock()     # 같은 판의 반송들이 방 잠금에서 부딪혀 사라지지 않게 차례로(리뷰 I3)


def _room_bounce(sender: str, receiver: str, why: str, text: str, wait: bool = False, lost: bool = False) -> None:
    """room-send 로 보낸 글이 받는 방에서 처리되지 못했을 때 보낸 방에 한 줄 — 마리나 이름으로, 답 꼬리 없이.
    lost=True 는 입력창에 끝내 못 넣은 것(못 받음), 아니면 받은 턴이 오류로 끊긴 것(어디까지 했는지 모름, 리뷰 I4).
    보낸 방이 잠들어 있으면 깨우지 않고 그 방 채널에만 남긴다(리뷰 I2). 클로드 방은 쉬길 기다릴 수 있어 데몬 판을 막지 않게 따로 돈다.
    곧 끝나는 프로세스(type)에선 wait=True — 스레드가 같이 죽는다."""
    import marina_discord_bot as mb
    import marina_discord_wake as mw
    if sender in (mw.NOTICE_SENDER, "터미널", receiver):
        return
    for cut in (" (답은:", " (형이 메인", " (끝나면 보고:"):
        text = text.split(cut)[0]
    shown = " ".join(text.split())
    shown = shown[:150] + ("…" if len(shown) > 150 else "")
    if lost:
        msg = f"⚠️ {receiver} 방이 네가 보낸 글을 못 받았어 — {why}. 보낸 글: {shown} · 필요하면 다시 보내거나 형에게 알려."
    else:
        msg = (f"⚠️ {receiver} 방이 네 글을 받았지만 처리 중 {why}로 턴이 끊겼어 — 어디까지 했는지는 그 방 채널에서 확인해. "
               f"보낸 글: {shown}")

    def go() -> None:
        with _BOUNCE_LOCK:
            try:
                rec = ms.find_session(sender)
                if not ms.tmux_alive(str(rec.get("tmux") or "")):      # 깨우지 않고 그 방의 방끼리 스레드에만
                    mw.post_room_line(rec, mb._dc(ms.load_config()), f"📨 마리나: {msg}")
                    return
                mw.room_send(sender, msg, sender_ref=mw.NOTICE_SENDER, notice=True)
            except Exception as exc:
                mb._log(f"room bounce {sender}: {exc!r}")
    if wait:
        go()
        return
    threading.Thread(target=go, name=f"room-bounce-{sender}", daemon=True).start()


def _pane_answer(rec: dict[str, Any], sd: Path, token: str, d: dict[str, Any], allow: bool) -> str:
    f = sd / f"perm-{token}.json"
    ch, name = str(rec.get("channelId")), str(rec.get("tmux") or "")
    if not d.get("ok"):
        return "누를 수 있는 권한 창이 아니야 — 터미널에서 골라 줘"
    try:                                              # 두 번 눌러도 한 번만 친다
        os.close(os.open(str(f.with_suffix(".answer")), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        return "이미 결정됐어"
    if time.time() - float(d.get("at") or 0) > PANE_PERM_TTL:
        _pane_perm_close(f, d, ch, "오래된 버튼이라 안 눌렀어")
        return "오래된 버튼이라 안 눌렀어 — 아직 창이 있으면 새 버튼이 와"
    got = _pane_prompt(name)
    if not got or got[0] != d.get("sig") or not got[3]:
        _pane_perm_close(f, d, ch, "화면이 바뀌어서 안 눌렀어")
        return "화면이 바뀌어서 안 눌렀어 — 지금 창이 있으면 새 버튼이 와"
    ms.tmux_leave_mode(name)
    r = ms._tmux("send-keys", "-t", f"={name}:", "Enter" if allow else "Escape")
    if r.returncode != 0:
        return "터미널에 못 쳤어 — 터미널에서 직접 골라 줘"
    _pane_perm_close(f, d, ch, "✅ 허용함" if allow else "⛔ 거부함")
    return "허용했어" if allow else "거부했어"
