"""마리나 Discord 봇 3: 질문 버튼(AskUserQuestion).

Claude 가 선택지 질문을 하면 PreToolUse 훅이 채널에 질문 메시지를 올린다 — 단일선택은 버튼, 다중선택은 드롭다운,
[✏️ 기타] 는 입력 팝업(봇이 띄움). 훅은 답이 다 모일 때까지 기다렸다가 updatedInput.answers 로 직접 넣는다(선택창이 안 뜬다,
형 2026-12-10). 훅이 물러났거나 죽은 뒤에 모인 답만 예전처럼 세션 tmux 의 셀렉터를 키로 구동한다.
키 계약은 마리나 모바일에서 실측한 것과 같다(marina_mobile._drive_selector 주석 참고).
앱·터미널에서 먼저 답하면 PostToolUse 훅이 메시지를 '답함'으로 정리한다.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import marina_session as ms
import marina_forum as mfo
import marina_hooks_stop as mhs
import marina_journal as mj
import marina_room_store as mst

STATE = "question.json"


def _opts(q: dict[str, Any]) -> list[dict[str, Any]]:
    o = q.get("options") if isinstance(q, dict) else None
    return [x if isinstance(x, dict) else {"label": str(x)} for x in o] if isinstance(o, list) else []


def keys_for(questions: list[dict[str, Any]], answers: list[Any]) -> list[Any]:
    """셀렉터 구동 키. 커서는 첫 옵션에서 시작. 'WAIT' = 다음 질문을 다시 그릴 때까지 기다림.
    단일: ↓N Enter · 다중: 항목마다 ↓ 후 Enter(토글), → 로 Submit 창, Enter · 기타: 옵션 다음 줄로 ↓ 후 타이핑
    (다중이면 Tab → Submit, Enter 확인) Enter · 여러 질문이면 끝에 Submit 화면 Enter."""
    keys: list[Any] = []
    for i, picks in enumerate(answers):
        if i:
            keys.append("WAIT")
        q = questions[i] if i < len(questions) else {}
        multi = bool(q.get("multiSelect")) if isinstance(q, dict) else False
        n = len(_opts(q))
        if isinstance(picks, dict):
            text = " ".join(str(picks.get("text") or "").split())[:2000]     # 줄바꿈은 중간 제출 — 공백으로(리뷰 I5)
            keys += ["Down"] * n + [("-l", "--", text)]
            if multi and i < len(answers) - 1:
                # 맨 끝이 아니면 Tab 은 다음 질문 칸이다 — Enter 를 더 치면 다음 질문 1번을 미리 고른다(실사용 2026-12-09)
                keys += ["Tab"]
            else:
                keys += (["Tab", "Enter"] if multi else []) + ["Enter"]
        elif not multi:
            keys += ["Down"] * (picks[0] if picks else 0) + ["Enter"]
        else:
            cur = 0
            for t in picks:
                keys += ["Down"] * max(0, t - cur) + ["Enter"]
                cur = max(cur, t)
            # 맨 끝 질문이면 → 가 Submit 칸이라 Enter 로 낸다. 뒤에 질문이 남았으면 → 가 다음 질문 칸이라 Enter 를 치면
            # 그 질문 1번이 골라져 한 칸씩 밀린다(실사용 2026-11-10 ovation) — 넘어가기만 한다
            keys += ["Right"] + (["Enter"] if i == len(answers) - 1 else [])
    if len(answers) > 1:
        keys += ["WAIT", "Enter"]
    return keys


def message_for(questions: list[dict[str, Any]], answers: list[Any]) -> str | None:
    """미리보기(preview) 달린 질문 화면엔 'Type something' 칸이 없다(2.1.290~ 실측 — ↓N 이 'Chat about this' 에 떨어져
    글이 버려졌다). 그런 질문에 글로 답했으면 셀렉터 대신 일반 메시지 한 줄로 보낸다. 아니면 None(셀렉터로)."""
    if not any(isinstance(a, dict) and any(o.get("preview") for o in _opts(q)) for q, a in zip(questions, answers)):
        return None
    parts = []
    for q, a in zip(questions, answers):
        ans = " ".join(str(a.get("text") or "").split()) if isinstance(a, dict) else _answer_label(q, a)
        parts.append(f"{' '.join(str(q.get('question') or '').split())} → {ans}")
    return ("[질문 답] " + " / ".join(parts))[:2000]


def _picked(q: dict[str, Any], a: list[int]) -> str:
    opts = _opts(q)
    return ", ".join(str(opts[i].get("label") or f"{i + 1}") for i in a if i < len(opts))


def _answer_label(q: dict[str, Any], a: Any) -> str:
    return "✏️ " + str(a.get("text") or "") if isinstance(a, dict) else _picked(q, a)


def render(ch: str, st: dict[str, Any], done: str = "") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, q in enumerate(st["questions"]):
        a = st["answers"][i]
        head = f"**❓ {q.get('header') or f'질문 {i + 1}'}** — {q.get('question') or ''}"
        if a is not None or done:
            out.append(ms_text((head + (f"\n→ {_answer_label(q, a)}" if a is not None else ""))[:900]))
            continue
        out.append(ms_text((head + "".join(f"\n-# {k + 1}. {o.get('label')} — {o.get('description')}"
                                           for k, o in enumerate(_opts(q)) if o.get("description")))[:900]))   # 메시지 글 합계 4000(리뷰 M2)
        opts = _opts(q)
        if q.get("multiSelect"):
            out.append({"type": 1, "components": [{"type": 3, "custom_id": f"mqm:{ch}:{i}", "min_values": 1,
                                                   "max_values": len(opts), "placeholder": "골라(여러 개 가능)",
                                                   "options": [{"label": str(o.get("label") or k + 1)[:100], "value": str(k)}
                                                               for k, o in enumerate(opts)][:25]}]})
            out.append({"type": 1, "components": [_other(ch, i)]})
        else:
            out.append({"type": 1, "components": [{"type": 2, "style": 1, "label": f"{k + 1}. {o.get('label')}"[:80],
                                                   "custom_id": f"mq:{ch}:{i}:{k}"} for k, o in enumerate(opts)][:4]
                        + ([] if st.get("route") else [_other(ch, i)])})
    if done:
        out.append(ms_text(f"-# {done}"))
    return out


def ms_text(content: str) -> dict[str, Any]:
    return {"type": 10, "content": content[:3900]}


def _other(ch: str, i: int) -> dict[str, Any]:
    return {"type": 2, "style": 2, "label": "✏️ 기타 입력…", "custom_id": f"mqo:{ch}:{i}"}


def _dc() -> ms.Discord:
    return ms.Discord(mst.read_token(ms.load_config()))


def _load(sd: Path) -> dict[str, Any] | None:
    try:
        st = json.loads((sd / STATE).read_text(encoding="utf-8"))
        return st if isinstance(st, dict) and isinstance(st.get("questions"), list) else None
    except (OSError, ValueError):
        return None


def _done_after(sd: Path, t: float) -> bool:
    try:
        return float((sd / "question-done-at").read_text()) >= t
    except (OSError, ValueError):
        return False


ROUTE_STATE = "route-ask.json"      # 세션 라우팅 카드 전용 — question.json 을 안 쓴다(질문 대기·정리·바쁨 판정이 이 카드를 못 보게)
ROUTE_QUESTION = {"question": "클로드 계정이 전부 한도 가까이 찼어(90%↑). 코덱스로 할까?", "header": "코덱스로?", "multiSelect": False,
                  "options": [{"label": "예, 코덱스로"}, {"label": "아니오, 기다리기"}]}


ROUTE_FIRST = "route-ask-first.txt"      # '예' 때 코덱스에 넘길 지시 원문(클로드 첫 지시와 같은 글) — 카드 json 을 키우지 않으려 따로, 0600
ROUTE_CLAIM = "route-ask.claim"          # '예'를 이긴 쪽이 route-ask.json 을 rename 해 둔 것 — route-codex(R1b)가 읽고 지운다


def route_ask(sdir: Path, ch: str, ref: str, first: str = "", sid: str = "", mid: str = "") -> None:
    """세션 라우팅: 클로드 계정이 진짜 다 찼으면(marina_accounts.route_ask_until) 이 방에 '코덱스로 할까?' 버튼(mq: 카드 모양)을 올린다.
    상태는 route-ask.json 에만, 다시 묻기 전까지의 시각(route-ask-until)은 게시에 성공한 뒤에만 적는다. 지시·세션은 이미 떴다. 실패는 로그 한 줄.
    first = 그 지시 원문(클로드가 받은 첫 지시) · sid = 그 클로드 대화 ID(새 방 첫 기동은 아직 없어 "") · mid = 지시 글 id. 게시에 성공해야 적는다."""
    import marina_accounts as mac
    sd = Path(sdir)
    try:
        until = mac.route_ask_until(sd, time.time())
        if until is None:
            return
        st: dict[str, Any] = {"questions": [ROUTE_QUESTION], "answers": [None], "route": True, "msg": ""}
        r = _dc()._req("POST", f"/channels/{ch}/messages", {"flags": 1 << 15, "components": render(ch, st), "allowed_mentions": {"parse": []}})
        st["msg"] = str(r.get("id") or "")
        st.update(sid=sid, mid=mid, ts=time.time())
        if first:
            fp = sd / ROUTE_FIRST
            fp.write_text(first)
            fp.chmod(0o600)
        mst._write_json(sd / ROUTE_STATE, st)
        mac.route_ask_mark(sd, until)
    except Exception as exc:
        import marina_discord_bot as mb
        mb._log(f"route-ask {ref}: 못 물음 {type(exc).__name__}: {str(exc)[:200]}")


def _route_stale(sd: Path, rec: dict[str, Any], claim: dict[str, Any]) -> str:
    """넘기기 전 '아직 유효한가' — 어긋나면 사용자에게 돌려줄 한 줄, 통과면 ""."""
    import marina_room_threads as mth
    import marina_local_model as mlm
    if mlm.involved(rec):
        return "젬마 방은 코덱스로 안 넘겨 — 그대로 둘게"
    if not (sd / ROUTE_FIRST).exists():
        return "그 지시 원문이 없어 — 그대로 둘게"
    if (sd / "codex-task.json").exists():
        return "이미 코덱스가 하는 중이야"
    if claim.get("sid") and claim.get("sid") != mth._live_sid(rec):
        return "다른 세션으로 넘어갔어 — 그대로 둘게"
    try:
        stopped = float((sd / "stopped-at").read_text().strip() or 0)
    except (OSError, ValueError):
        stopped = 0.0
    if stopped > float(claim.get("ts") or 0):
        return "그 지시는 이미 끝났어 — 그대로 둘게"
    return ""


def _spawn_route_codex(ref: str) -> None:
    """'예' 뒤 넘기기 본체(`marina session route-codex <ref>`, R1b)를 떼어 낸 프로세스로 — 버튼 답은 3초 안에 돌려줘야 한다."""
    subprocess.Popen([sys.executable, str(Path(ms.__file__).resolve()), "route-codex", ref],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _route_answer(sd: Path, ch: str, ref: str, st: dict[str, Any], qi: int, picks: list[int] | None, text: str | None, message: str) -> str:
    """'코덱스로 할까?' 카드의 답 — room-events 에 한 줄 남기고 카드를 정리한다. 세션엔 키를 안 친다.
    '예' 는 route-ask.json 을 route-ask.claim 으로 rename(원자적) 해 이긴 쪽만 진행 — 아직 유효하면 route-codex 를 스폰, 아니면 안 넘기고 파일 정리."""
    import marina_discord_roomsend as mrs
    if str(st.get("msg")) != str(message):
        return "지난 질문이야 — 지금 질문 메시지에서 골라 줘"
    if qi != 0 or text is not None or not picks or picks[0] not in (0, 1):
        return "고를 수 없는 선택지야"
    yes = picks[0] == 0
    claim = sd / ROUTE_CLAIM
    if yes:
        try:
            os.rename(sd / ROUTE_STATE, claim)
        except OSError:
            return "이미 처리했어"
        try:
            claim_st = json.loads(claim.read_text())
        except (OSError, ValueError):
            claim_st = st
    else:
        (sd / ROUTE_STATE).unlink(missing_ok=True)
    mrs.append_room_event(mst.marina_home(), {"ts": time.time(), "type": "route-ask", "from": ref, "answer": "yes" if yes else "wait"})
    try:
        _dc()._req("PATCH", f"/channels/{ch}/messages/{st['msg']}", {"components": render(ch, dict(st, answers=[picks]), "답함")})
    except mst.SessionError:
        pass
    if not yes:
        return "알았어 — 풀릴 때까지 기다릴게"
    rec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(ch)), {})
    why = _route_stale(sd, rec, claim_st)
    if why:
        for n in (ROUTE_CLAIM, ROUTE_FIRST):
            (sd / n).unlink(missing_ok=True)
        return why
    _spawn_route_codex(ref)
    return "코덱스로 넘기는 중…"


def _posted(st: dict[str, Any]) -> str:
    """질문 카드의 디코 글 id — 통이 늦게 올렸으면 그 id, 아직 없으면 ""."""
    return mj.post_id(st.get("msg"), f"q:{st.get('msg')}:1")


def post_question(sdir: str, ch: str, tool_input: dict[str, Any], started: float | None = None,
                  hook_pid: int | None = None) -> bool:
    """질문 카드를 올린다. 상태를 새로 썼으면 True(이 카드가 지금 질문을 맡음). hook_pid = 답을 기다리는 훅(있으면 키를 치지 않는다)."""
    sd = Path(sdir)
    started = time.time() if started is None else started
    qs = [q for q in (tool_input.get("questions") or []) if isinstance(q, dict)][:5]
    if not qs:
        return False
    st = {"questions": qs, "answers": [None] * len(qs), "msg": "", "tid": mfo.current_post(sd), "hookPid": hook_pid}   # tid = 답 필요를 단 포럼 글
    dc = mj.quick(_dc(), ch)
    lid = mj.local_id() if mj.enabled(ch) else ""          # 켜진 방의 nonce — 통이 다시 보낼 때도 같은 값
    try:
        if lid and mj.backlog(ch):
            raise mst.SessionError("backlog")
        r = dc._req("POST", f"/channels/{ch}/messages", {"flags": 1 << 15, "components": render(ch, st),
                                                          "allowed_mentions": {"parse": []},
                                                          **({"nonce": lid, "enforce_nonce": True} if lid else {})})
        st["msg"] = str(r.get("id") or "")
    except mst.SessionError:
        if not mj.enabled(ch):
            raise
        st["msg"] = lid                     # 디코 카드가 없어도 모도리에서 답할 수 있게
    local, lost = mj.is_local(st["msg"]), False
    lockf = mhs._wait_lock(sd / "question.lock", timeout=5.0)
    try:
        cur = _load(sd)
        # 올리는 사이 앱·터미널에서 이미 답했다(리뷰 I2) · 늦게 살아난 훅과 봇이 같은 질문을 둘 다 올렸다 — 늦은 쪽은 거둔다
        dup = bool(cur and cur.get("msg") and cur["questions"][:1] == qs[:1])
        # 한 턴에 질문을 연달아 띄우면 터미널은 앞 것부터 묻는다 — 앞 카드를 덮으면 그 버튼이 '지난 질문'으로 튕긴다(실사용 11-29).
        # 뒤 카드는 접어 두고, 앞 질문이 끝나면 봇(pane_ask)이 기록에서 뒤 질문을 다시 올린다
        queued = bool(cur and cur.get("msg") and not dup and any(a is None for a in cur.get("answers") or []))
        if not (_done_after(sd, started) or dup or queued):
            mst._write_json(sd / STATE, st)
            for i, q in enumerate(qs if st["msg"] else []):          # 잠금 안 — 답이 줄보다 먼저 오지 않게
                line = mj.record(ch, "question", key=f"q:{st['msg']}:{i + 1}", text=str(q.get("question") or ""),
                          discord_id="" if local else st["msg"], data={"card": st["msg"], "n": i + 1, "options": [str(o.get("label") or "") for o in _opts(q)],
                                "details": [str(o.get("description") or "") for o in _opts(q)],
                                "multi": bool(q.get("multiSelect")), "other": True, "nonce": lid})
                lost = lost or (local and line is None)
                if local:
                    mj.retry(line)
                else:
                    mj.sent(line, st["msg"])
            if lost:                                  # 디코에도 기록에도 없다 — 아무도 못 답하니 선택창으로
                (sd / STATE).unlink(missing_ok=True)
    finally:
        if lockf:
            lockf.close()
    if _done_after(sd, started) or dup or queued:
        note = "중복 — 위 카드에서 골라 줘" if dup else "답함" if _done_after(sd, started) else "앞 질문에 답하면 이어서 다시 올릴게"
        try:
            if not local:
                dc._req("PATCH", f"/channels/{ch}/messages/{st['msg']}", {"components": render(ch, st, note)})
        except mst.SessionError:
            pass
        return False
    if lost:
        return False
    if st["tid"]:
        mfo.set_post_state(dc, st["tid"], "답 필요")
    ms.dashboard_signal()
    return True


def hook_alive(st: dict[str, Any]) -> bool:
    """답을 기다리는 훅이 살아 있나 — 살아 있으면 그 훅이 답을 가져간다(키를 치지 않는다)."""
    try:
        pid = int(st.get("hookPid") or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def answers_for(questions: list[dict[str, Any]], answers: list[Any]) -> dict[str, str]:
    """AskUserQuestion updatedInput.answers — 질문 글 → 고른 이름(여러 개면 ', ' 로 잇고, 글 답이면 그 글)."""
    return {str(q.get("question") or ""): (str(a.get("text") or "") if isinstance(a, dict) else _picked(q, a))
            for q, a in zip(questions, answers)}


def wait_answers(sd: Path, ch: str, msg: str, until: float, poll: float = 1.0) -> dict[str, str] | None:
    """훅이 Discord 답을 기다린다. 다 모이면 답을 돌려준다 — 카드 정리('답함')는 PostToolUse 가 떼어 내 한다(Discord 왕복에
    훅 제한을 쓰지 않게, 리뷰 I3). 질문이 정리됐으면(멈춤·새 지시) None. 시간이 다 됐거나 훅을 띄운 셸이 죽었으면(Esc)
    훅 표시를 지우고 None — 늦은 답은 예전처럼 선택창을 키로 구동한다."""
    parent = os.getppid()
    while True:
        orphan = os.getppid() != parent
        last = orphan or time.time() >= until
        lockf = mhs._wait_lock(sd / "question.lock", timeout=5.0) if last else None
        try:
            st = _load(sd)
            if not st or str(st.get("msg")) != str(msg):
                return None
            if all(a is not None for a in st["answers"]) and not orphan:
                return answers_for(st["questions"], st["answers"])
            if last:
                st["hookPid"] = None
                mst._write_json(sd / STATE, st)
                return None
        finally:
            if lockf:
                lockf.close()
        time.sleep(poll)


def pending_input(transcript: "Path | None") -> dict[str, Any] | None:
    """기록에서 아직 답(tool_result)이 없는 마지막 AskUserQuestion 의 입력 — 훅이 못 올린 질문을 봇이 되살릴 때 쓴다."""
    if not transcript:
        return None
    try:
        lines = transcript.read_bytes()[-2_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    open_: dict[str, dict[str, Any]] = {}
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        c = (row.get("message") or {}).get("content") if isinstance(row, dict) else None
        for b in c if isinstance(c, list) else []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") == "AskUserQuestion" and isinstance(b.get("input"), dict):
                open_[str(b.get("id"))] = b["input"]
            elif b.get("type") == "tool_result":
                open_.pop(str(b.get("tool_use_id")), None)
    return list(open_.values())[-1] if open_ else None


def _spawn_drive(tmux: str, channel: str) -> None:
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "drive", tmux, channel],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def answer(channel: str, user: str, qi: int, picks: list[int] | None = None, text: str | None = None,
           message: str = "", verified: bool = False) -> str:
    import marina_discord_bot as mb
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    if not rec:
        return "모르는 채널이야"
    dc = mj.quick(_dc(), channel)
    if not verified and not mb._allowed(rec, channel, user, dc):
        return "답할 권한이 없어"
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        rst = json.loads((sd / ROUTE_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rst = None
    if isinstance(rst, dict) and message and str(rst.get("msg")) == str(message):      # 세션 라우팅 카드 — 진짜 질문과 따로
        return _route_answer(sd, channel, f"{rec.get('project')}/{rec.get('task')}", rst, qi, picks, text, message)
    lockf = mhs._wait_lock(sd / "question.lock", timeout=5.0)
    try:
        st = _load(sd)
        if not st:
            return "지금 답할 질문이 없어"
        if message and str(message) not in (str(st.get("msg")), _posted(st)):
            return "지난 질문이야 — 지금 질문 메시지에서 골라 줘"          # 리뷰 C1
        if all(x is not None for x in st["answers"]):
            return "이미 다 답했어"                                        # 리뷰 I1
        if not 0 <= qi < len(st["questions"]):
            return "없는 질문이야"
        q = st["questions"][qi]
        if text is not None:
            text = text.strip()[:2000]
            if not text:
                return "글을 써 줘"
            a: Any = {"text": text}
        else:
            n = len(_opts(q))
            picks = sorted(set(int(p) for p in (picks or [])))
            if not picks or any(p < 0 or p >= n for p in picks) or (len(picks) > 1 and not q.get("multiSelect")):
                return "고를 수 없는 선택지야"
            a = picks
        st["answers"][qi] = a
        complete = all(x is not None for x in st["answers"])
        # 적기 전에 본다 — 훅은 다 모인 답을 보는 즉시 읽고 끝난다. 카드를 고친 뒤에 보면 '죽은 훅'으로 보여
        # 이미 들어간 답을 키로 또 치려다 카드가 '입력 못 했어' 로 바뀐다(형 2026-12-23)
        hooked = hook_alive(st)
        mst._write_json(sd / STATE, st)
        mj.update(f"q:{st['msg']}:{qi + 1}", data={"answer": _answer_label(q, a), "closed": True})
        try:
            if _posted(st):
                dc._req("PATCH", f"/channels/{channel}/messages/{_posted(st)}",
                        {"components": render(channel, st, "입력하는 중…" if complete else "")})
        except mst.SessionError:
            pass
    finally:
        if lockf:
            lockf.close()
    if complete:
        if hooked:                             # 훅이 기다리고 있다 — 훅이 답을 넣는다(선택창이 안 떠 있다)
            return "다 골랐어 — 세션에 입력할게"      # bot.ts 가 이 문구만 조용히 넘긴다(다르면 채널에 공개로 뜬다)
        _spawn_drive(str(rec.get("tmux") or ""), str(channel))
        return "다 골랐어 — 세션에 입력할게"
    return "골랐어"


def _screen(tmux: str) -> str:
    return ms._tmux("capture-pane", "-p", "-t", tmux).stdout or ""


def _selector_visible(screen: str) -> bool:
    return "enter to select" in screen.lower() or any(l.lstrip().startswith("❯ 1.") for l in screen.splitlines())


def _question_visible(screen: str, q: dict[str, Any]) -> bool:
    """이 질문의 셀렉터인가 — 문구(앞 20자)까지 맞아야 친다. '❯ 1. Yes' 권한 창 등에 치지 않게(리뷰 C2)."""
    key = " ".join(str(q.get("question") or "").split())[:20]
    # 여러 줄 질문은 줄마다 '│ ' 테두리가 붙어 그려진다 — 앞 20자가 줄바꿈에 걸치면 '│' 가 끼어 안 맞는다(실사용 10-30)
    flat = " ".join(screen.replace("│", " ").split())
    return _selector_visible(screen) and bool(key) and key in flat


def _wait_quiet(tmux: str, timeout: float) -> None:
    """다음 화면을 다 그릴 때까지 — 0.4초 동안 안 바뀌면 됐다."""
    end, last, still = time.time() + timeout, _screen(tmux), time.time()
    while time.time() < end:
        time.sleep(0.1)
        cur = _screen(tmux)
        if cur != last:
            last, still = cur, time.time()
        elif time.time() - still >= 0.4:
            return


def drive(tmux: str, channel: str, pause: float = 0.25) -> None:
    """모은 답을 셀렉터에 친다. 질문마다 그 질문 화면인지 확인하고, 아니면(앱에서 이미 답함·권한 창 등) 멈추고 알린다."""
    rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(channel)), None)
    sd = Path(str((rec or {}).get("stateDir") or "/nonexistent"))
    st = _load(sd)
    if not st or any(a is None for a in st["answers"]):
        return
    msg = message_for(st["questions"], st["answers"])
    if msg is not None:
        if ms.tmux_alive(tmux):
            ms.tmux_leave_mode(tmux)
        if not _question_visible(_screen(tmux) if ms.tmux_alive(tmux) else "", st["questions"][0]):
            done(sd, channel, "입력 못 했어 — 질문 화면이 안 보여. 터미널·앱에서 답해 줘")
            return
        ms._tmux("send-keys", "-t", tmux, "Escape")       # 질문을 닫으면 턴이 끝나고 입력창이 빈다
        _wait_quiet(tmux, 3.0)
        ms._tmux("send-keys", "-t", tmux, "-l", "--", msg)
        time.sleep(0.6 if pause >= 0.25 else pause)   # 글과 Enter 가 붙으면 붙여넣기로 보고 Enter 를 먹는다(테스트는 pause 를 줄임)
        ms._tmux("send-keys", "-t", tmux, "Enter")
        done(sd, channel, "답함(글 — 메시지로 보냄)")
        return
    segs: list[list[Any]] = [[]]
    for k in keys_for(st["questions"], st["answers"]):
        if k == "WAIT":
            segs.append([])
        else:
            segs[-1].append(k)
    for i, seg in enumerate(segs):
        if i:
            _wait_quiet(tmux, 3.0)
        if ms.tmux_alive(tmux):
            ms.tmux_leave_mode(tmux)
        screen = _screen(tmux) if ms.tmux_alive(tmux) else ""
        ok = _question_visible(screen, st["questions"][i]) if i < len(st["questions"]) else _selector_visible(screen)
        if not ok:
            done(sd, channel, "입력 못 했어 — 질문 화면이 안 보여. 터미널·앱에서 답해 줘")
            return
        for k in seg:
            ms._tmux("send-keys", "-t", tmux, *(list(k) if isinstance(k, tuple) else [k]))
            time.sleep(pause)


def done(sd: Path, ch: str, note: str = "답함") -> None:
    """질문이 끝났다(어디서 답했든·취소·포기). 버튼을 없애고 상태를 지운다. 늦게 올라올 질문 메시지도 보고 물러나게 시각을 남긴다."""
    lockf = mhs._wait_lock(sd / "question.lock", timeout=5.0) if sd.is_dir() else None
    try:
        if sd.is_dir():
            (sd / "question-done-at").write_text(f"{time.time()}\n")
        st = _load(sd)
        if not st:
            return
        try:
            (sd / STATE).unlink()
        except OSError:
            pass
    finally:
        if lockf:
            lockf.close()
    for i in range(len(st.get("questions") or [])):
        mj.update(f"q:{st.get('msg')}:{i + 1}", data={"closed": True})
    dc = mj.quick(_dc(), ch)
    try:
        if _posted(st):
            dc._req("PATCH", f"/channels/{ch}/messages/{_posted(st)}", {"components": render(ch, st, note)})
    except mst.SessionError:
        pass
    if st.get("tid"):
        mfo.set_post_state(dc, str(st["tid"]), "진행중")        # 질문이 끝났으니 답 필요를 내린다
    ms.dashboard_signal()


def main(argv: list[str]) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="marina_discord_ask")
    sub = p.add_subparsers(dest="cmd", required=True)
    po = sub.add_parser("post")
    po.add_argument("sdir"); po.add_argument("channel"); po.add_argument("started", type=float)
    dn = sub.add_parser("done")
    dn.add_argument("sdir"); dn.add_argument("channel")
    an = sub.add_parser("answer")
    an.add_argument("--channel", required=True); an.add_argument("--user", required=True)
    an.add_argument("--q", type=int, required=True)
    an.add_argument("--picks", default=""); an.add_argument("--text", default=None); an.add_argument("--message", default="")
    dr = sub.add_parser("drive")
    dr.add_argument("tmux"); dr.add_argument("channel")
    a = p.parse_args(argv)
    try:
        if a.cmd == "post":
            post_question(a.sdir, a.channel, json.loads(sys.stdin.read() or "{}"), started=a.started)
        elif a.cmd == "done":
            done(Path(a.sdir), a.channel)
        elif a.cmd == "answer":
            picks = [int(x) for x in a.picks.split(",") if x.strip().isdigit()]
            print(answer(a.channel, a.user, a.q, picks=picks or None, text=a.text, message=a.message))
        elif a.cmd == "drive":
            drive(a.tmux, a.channel)
    except mst.SessionError as exc:
        print(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
