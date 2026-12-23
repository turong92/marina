"""프롬프트·권한·질문 훅 — 훅 입구(_hook_entry)·되살리기·캐시 유지 문구"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_guards as mgd
import marina_hooks_activity as mha
import marina_journal as mj
import json
import marina_engine
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_threads as mth


def clear_suggest(sd: Path, ch: str, dc: "Discord") -> None:
    """[▶ 추천] 버튼 떼기 — 다음 지시가 오면 바로(늦게 바뀌는 표시 금지)."""
    import marina_session as ms
    try:
        (sd / "suggest-cleared-at").write_text(f"{time.time()}\n")   # 늦게 끝나는 추천 대기자가 보고 물러난다(리뷰 I4)
    except OSError:
        pass
    f = sd / "suggest.json"
    try:
        sug = json.loads(f.read_text(encoding="utf-8"))
        f.unlink()
    except (OSError, ValueError):
        return
    try:
        dc._req("PATCH", f"/channels/{ch}/messages/{sug.get('msg')}", {"components": []})
    except mst.SessionError:
        pass


_SENT_IDS = re.compile(r"sent (?:\d+ parts )?\(ids?: ([\d, ]+)\)")


def last_reply_id(transcript: Path) -> str:
    """이번 턴(마지막 지시 이후)에 답장 도구가 보낸 마지막 메시지 ID. 여러 조각이면 마지막 조각(리뷰 I6)."""
    import marina_session as ms
    try:
        lines = transcript.read_bytes()[-1_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    reply_uses: set[str] = set()
    last = ""
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        content = (row.get("message") or {}).get("content") if isinstance(row, dict) else None
        if row.get("type") == "user" and (isinstance(content, str) or (isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "text" for b in content))):
            last = ""                                   # 새 지시 = 새 턴
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") in mru._REPLY_TOOLS:
                reply_uses.add(str(b.get("id")))
            elif b.get("type") == "tool_result" and str(b.get("tool_use_id")) in reply_uses:
                for t in ([b["content"]] if isinstance(b.get("content"), str) else
                          [str(x.get("text") or "") for x in b.get("content") or [] if isinstance(x, dict)]):
                    m = _SENT_IDS.search(t)
                    if m:
                        last = [x.strip() for x in m.group(1).split(",") if x.strip()][-1]
    return last


def _spawn_suggest(tmux: str, ch: str, msg: str) -> None:
    bot = Path(__file__).resolve().with_name("marina_discord_bot.py")
    subprocess.Popen([sys.executable, str(bot), "suggest", tmux, ch, msg, str(time.time())],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


PERM_WAIT = 300.0


def _turn_from_terminal(transcript: Path, ch: Any) -> bool:
    """이번 턴을 연 입력이 터미널에서 직접 친 말인가(Discord 메시지·백그라운드 알림이 아님) — 그땐 터미널 권한 창이 맞다."""
    import marina_session as ms
    if transcript.name.startswith("rollout-"):
        import marina_codex
        return marina_codex.turn_from_terminal(transcript, ch)
    try:
        lines = transcript.read_bytes()[-1_000_000:].decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for raw in reversed(lines):
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("type") != "user" or row.get("isMeta"):
            continue                     # isMeta = 하네스가 끼운 줄(사진 Read 의 '[Image: …]' 등) — 사람이 친 말이 아니다(12-21)
        c = (row.get("message") or {}).get("content")
        texts = [c] if isinstance(c, str) else [str(b.get("text") or "") for b in c or []
                                                if isinstance(b, dict) and b.get("type") == "text"]
        if not texts:
            continue                     # 도구 결과 — 더 위로
        t = "\n".join(texts)
        chans = mth._chans(ch)
        return not any(m.group(1) in chans for m in mth._CHANNEL_TAG.finditer(t)) and "<task-notification>" not in t
    return False


def _log_perm_request(s: dict[str, Any], payload: dict[str, Any], note: str = "") -> None:
    """무시 모드에서도 뜨는 권한 요청의 범인을 모은다(형 2026-11-09) — 맥 안 파일(600)에만 원문. 실패해도 요청은 그대로."""
    import marina_session as ms
    try:
        inp = payload.get("tool_input") or {}
        row = {"at": time.strftime("%m-%d %H:%M:%S"), "room": f"{s.get('project')}/{s.get('task')}",
               "tool": str(payload.get("tool_name") or ""), "mode": payload.get("permission_mode"),
               "agent": payload.get("agent_type") or "", "input": str(inp.get("command") or inp.get("file_path") or json.dumps(inp, ensure_ascii=False))[:2000]}
        if note:
            row["note"] = note
        p = mst.marina_home() / "perm-requests.jsonl"
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def hook_permission(payload: dict[str, Any], wait: float = PERM_WAIT, poll: float = 1.0) -> "dict[str, Any] | None":
    """권한 창 대신 채널에 [허용][거부]. 누를 때까지 기다린다(그동안 터미널 창은 숨겨짐 — 하네스 문서). 시간이 지나면 결정 없이
    돌려줘 원래 권한 창으로. 명령 원문은 안 보낸다(도구 이름·설명만). AskUserQuestion 은 질문 버튼이,
    ExitPlanMode 는 계획을 봐야 하니 터미널이 맡는다. 터미널에서 직접 친 지시도 터미널 창으로(리뷰 I7)."""
    import marina_session as ms
    start = time.time()
    s = ms._session_from_env()
    tool = str(payload.get("tool_name") or "")
    if not s or s.get("kind") in mru.CHAT_KINDS or tool in ("AskUserQuestion", "ExitPlanMode", ""):
        return None
    if tool == "Bash" and payload.get("permission_mode") == "bypassPermissions":
        # 무시 모드에서도 하네스가 복잡한 셸(루프·$(…)·sed -i·rm 글롭)을 판단 못 해 묻는다 — 형 2026-12-06 "이런거좀 안하게".
        # 진짜 위험한 rm 은 PreToolUse rm 가드가 이보다 먼저 막는다. 범인 기록은 계속 남긴다.
        _log_perm_request(s, payload, note="auto-allow")
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}
    sd, ch = Path(str(s["stateDir"])), str(s["channelId"])
    if ms._turn_from_terminal(Path(str(payload.get("transcript_path") or "/nonexistent")), mth.room_chans(s)):
        return None
    _log_perm_request(s, payload)
    _, label, what = mha.tool_activity(tool, payload.get("tool_input") or {})
    token = uuid.uuid4().hex[:12]
    f, ans = sd / f"perm-{token}.json", sd / f"perm-{token}.answer"
    text = (f"🔐 **권한 요청** — `{tool}` {label}" + (f": {what}" if what else "")
            + f"\n-# {int(wait // 60) or 1}분 안에 안 누르면 터미널 권한 창으로 넘어가")
    dc = mj.quick(ms.Discord(mst.read_token(ms.load_config())), ch)
    mst._write_json(f, {"token": token, "msg": ""})      # 버튼보다 먼저 — 빨리 눌러도 '없는 요청'이 안 되게(리뷰 I3)
    msg, answer = "", ""
    import signal
    def _bye(*_: Any) -> None:
        raise SystemExit(0)
    try:
        signal.signal(signal.SIGTERM, _bye)          # 하네스가 훅을 끊어도 버튼·기록은 정리(리뷰 I2)
    except ValueError:
        pass                                          # 메인 스레드가 아니면(테스트) 생략
    try:
        noted = mj.perm_open(ch, token, text.split("\n")[0], str(payload.get("session_id") or ""))    # 기록 먼저
        try:
            if not mj.claim(noted):                   # 앞 줄이 밀려 있다 — 통이 순서대로 올린다
                raise mst.SessionError("backlog")
            msg = str(dc._req("POST", f"/channels/{ch}/messages", {
                **mj.stamp(noted), "content": text, "allowed_mentions": {"parse": []},
                "components": [{"type": 1, "components": [
                    {"type": 2, "style": 3, "label": "허용", "custom_id": f"mperm:a:{ch}:{token}"},
                    {"type": 2, "style": 4, "label": "거부", "custom_id": f"mperm:d:{ch}:{token}"}]}]}).get("id") or "")
            mj.sent(noted, msg)
        except mst.SessionError:
            if noted is None:                         # 디코에도 기록에도 없으면 터미널 권한 창
                return None
            mj.retry(noted)
        mst._write_json(f, {"token": token, "msg": msg})
        end = start + wait                            # 훅 시작부터 — 느린 Discord 때문에 훅 제한을 넘지 않게(리뷰 I4)
        while time.time() < end:
            try:
                answer = ans.read_text().strip()
            except OSError:
                answer = ""
            if answer:
                break
            time.sleep(poll)
    finally:
        for x in (f, ans):
            try:
                x.unlink()
            except OSError:
                pass
        mj.perm_close(token, {"allow": "허용", "deny": "거부"}.get(answer, ""))
        msg = msg or mj.post_id("L", f"perm:{token}")      # 통이 늦게 올린 카드
        if msg:
            dc = mj.quick(ms.Discord(mst.read_token(ms.load_config())), ch)     # 한 번 못 닿은 객체는 계속 실패한다
            note = {"allow": "✅ 허용함", "deny": "⛔ 거부함"}.get(answer, "⌛ 넘어감 — 터미널에서 결정")
            try:
                dc._req("PATCH", f"/channels/{ch}/messages/{msg}", {"content": text.split("\n")[0] + f"\n-# {note}", "components": []})
            except mst.SessionError:
                pass
    if answer == "allow":
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}
    if answer == "deny":
        return {"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                       "decision": {"behavior": "deny", "message": "형이 거부함"}}}
    return None


QUESTION_WAIT = 21600.0              # 새 설정의 질문 훅 기다림(6시간) — 넘기면 선택창으로 물러난다


QUESTION_HOOK_DEFAULT_WAIT = 30.0    # --wait 없는 옛 설정(훅 제한 60초)에서 불렸을 때 — 파이썬 기동이 느려도 잘리기 전에 물러난다


def hook_question(payload: dict[str, Any], wait: float = QUESTION_HOOK_DEFAULT_WAIT,
                  poll: float = 1.0) -> "dict[str, Any] | None":
    """AskUserQuestion 이 뜨는 순간: 채널에 질문 카드를 올리고 Discord 답을 기다렸다가 allow + updatedInput.answers 로
    돌려준다 — 터미널 선택창이 아예 안 떠서 키 흉내가 필요 없다(형 2026-12-10 "매일 하나씩 생기면 버그냐", 2.1.340 실측).
    시간이 다 되면 None(선택창이 뜨고, 늦은 답은 예전처럼 키로 구동). 올리기 전에 글 검사(영어·오타 의심) — 걸리면
    올리지 않고 deny 를 돌려준다(형 2026-12-07 "오타 왜 자꾸 나냐")."""
    import marina_session as ms
    start = time.time()
    s = ms._session_from_env()
    if not s or s.get("kind") in mru.CHAT_KINDS or payload.get("tool_name") != "AskUserQuestion":
        return None
    ti = payload.get("tool_input") or {}
    deny = mgd._outgoing_guard("AskUserQuestion", ti, s)
    if deny:
        return deny
    import marina_discord_ask as ask
    sd, ch = Path(str(s["stateDir"])), str(s["channelId"])
    # 터미널에서 직접 친 턴이면 터미널 선택창이 맞다 — 카드만 올리고 기다리지 않는다(권한 버튼과 같은 규칙, 리뷰 I2)
    here = ms._turn_from_terminal(Path(str(payload.get("transcript_path") or "/nonexistent")), mth.room_chans(s))
    if not ask.post_question(str(sd), ch, ti, started=start, hook_pid=None if here else os.getpid()) or here:
        return None
    st = ask._load(sd) or {}
    import signal
    def _bye(*_: Any) -> None:
        raise SystemExit(0)
    try:
        signal.signal(signal.SIGTERM, _bye)          # 하네스가 훅을 끊으면(Esc) 카드를 정리하고 나간다
    except ValueError:
        pass                                          # 메인 스레드가 아니면(테스트) 생략
    try:
        got = ask.wait_answers(sd, ch, str(st.get("msg") or ""), until=start + wait, poll=poll)
    except SystemExit:
        ask.done(sd, ch, "취소")
        raise
    if got is None:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "updatedInput": dict(ti, answers=got)}}


def hook_question_done(payload: dict[str, Any]) -> None:
    import marina_session as ms
    s = ms._session_from_env()
    if not s or payload.get("tool_name") != "AskUserQuestion":
        return
    ms._spawn_question_done(str(s["stateDir"]), str(s["channelId"]))     # 떼어 낸다 — Discord 왕복에 Claude 를 붙잡지 않게(리뷰 I7)


def _spawn_question_done(sdir: str, ch: str) -> None:
    ask = Path(__file__).resolve().with_name("marina_discord_ask.py")
    subprocess.Popen([sys.executable, str(ask), "done", sdir, ch],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def _spawn_slash(tmux: str, cmd: str, mid: str) -> None:
    import marina_session as ms
    s = ms._session_from_env() or {}
    bot = Path(__file__).resolve().with_name("marina_discord_bot.py")
    subprocess.Popen([sys.executable, str(bot), "slash", tmux, cmd, str(s.get("channelId") or ""), mid],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


RESUME_TEXT = ("[마리나] 재시작 전에 받은 Discord 메시지에 답하지 못하고 끊겼어. "
               "바로 위 그 메시지에 이어서 답하고, 답은 Discord reply 로 보내 줘.")


NUDGE_TEXT = ("[마리나] 방금 받은 Discord 메시지에 답장을 못 보내고 턴이 끝났어. "
              "도구가 그때 아직 안 붙어 있었을 수 있어 — 다시 해 보고, 답은 Discord reply 로 보내 줘. "
              "답할 글이 방 채널인지 스레드인지 헷갈리면 받은 글의 chat_id 를 확인하고 그 chat_id 로 보내.")


NUDGE_TRIES = 3


# 방 캐시(1시간) 손쓰기 — marina_discord_idle.Idler.keep_tick 이 치는 고정 문구. 훅은 이 머리말로 '사람이 한 말이 아님'을 안다.
KEEPALIVE_MARK = "[마리나 캐시 유지]"


# 핑이 형의 답·글과 한 턴에 섞여 들어올 수 있다(2026-12-20 질문 답이 '.' 에 묻혀 사라짐). 그때는 핑을 버리고 그쪽을 처리하게 한다.
KEEPALIVE_TEXT = (KEEPALIVE_MARK + " 이 글만 왔으면 '.' 만 출력해(도구·Discord 쓰지 마). "
                  "같이 온 다른 입력(형의 글·질문 답·도구 결과·알림)이 있으면 이 글은 무시하고 그걸 평소대로 처리해.")


COMPACT_KEEP_TEXT = ("/compact 지금 하던 일·형이 정한 것(원문)·건드린 파일 경로·확인한 숫자와 검증 상태·다음 할 일·막힌 것은 빠짐없이 남기고, "
                     "끝난 탐색 과정과 도구 출력은 줄여라.")


# 자동 /compact 직전에 한 턴 — 압축이 사실을 요약에 묻어 잃지 않게 메모리에 먼저 저장시킨다(memory flush). 캐시 유지 글과 같은 머리말 = 사람 말이 아니다.
FLUSH_TEXT = (KEEPALIVE_MARK + " 곧 대화를 압축한다. 그 전에 이번 대화에서 오래 갈 것(형의 지시·선호, 결정, 진행 상황, 알아낸 절차)을 "
              "메모리 규칙대로 메모리 폴더에 저장하고(이미 있으면 그 파일을 고침), 형 지시는 docs/handoff/owner-decisions.md 와 대조해라. "
              "저장만 하고 Discord 엔 보내지 마라.")


# 컨텍스트가 차서 마리나가 압축을 친 방(HARD)에 압축이 끝난 뒤 한 번 치는 글 — 사람 글처럼 다룬다(일을 다시 시작하는 턴).
CONTINUE_TEXT = "[마리나] 압축 끝났어 — 압축 전에 하던 일을 진행 문서·요약 기준으로 이어서 진행해. 끝나면 Discord 로 보고."


def _keepalive_flag(sd: Path) -> Path:
    return sd / "keepalive-turn"


FLUSH_MAX_WAIT = 900.0            # 메모리 저장(flush) 턴을 친 뒤 이 안에 압축을 못 쳤으면 flush 표시를 버리고 평소 로직으로(idle.py 가 쓴다)


KEEPALIVE_FLAG_FRESH = FLUSH_MAX_WAIT + 300.0   # flush 턴은 길 수 있어 FLUSH_MAX_WAIT 보다 길어야 그 Stop 이 사람 활동(stopped-at)으로 새지 않는다. 표식이 이만큼 지나면 그 턴의 Stop 은 안 온 것 — 다음 Stop 은 정상 처리


def is_keep_prompt(text: str) -> bool:
    """마리나가 캐시 때문에 친 글(캐시 유지 글·컴팩트) — 사람이 한 말이 아니다."""
    return text.startswith(KEEPALIVE_MARK) or text == COMPACT_KEEP_TEXT


def nudge_unanswered(rec: dict[str, Any], transcript: "Path | None") -> bool:
    """턴이 'Discord 지시 → 답장 없이 끝' 으로 끝났으면 그 지시를 한 번 더 깨운다.
    2026-10-16 #daeun: MCP(캘린더·Discord)가 아직 붙는 중이라 reply 도구가 없어 "붙는 대로 할게요" 하고
    턴이 끝났고, 아무도 다시 깨우지 않아 23분 뒤 다은이 재촉할 때까지 멈춰 있었다.
    **한 지시에 세 번까지** — 시계로 세지 않는다(깨운 글 자체가 기록에 끼어들어 시계식 상한은 1회로 죽었다, 리뷰 I2).
    다음 지시가 오면 그 id 로 다시 세 번. 재시작 이어받기가 방금 글을 넣었으면 비켜 준다(두 글이 겹치지 않게)."""
    import marina_session as ms
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    eng = marina_engine.engine_of(rec)
    if (rec.get("kind") not in mru.CHAT_KINDS and eng.HAS_CHANNEL_PLUGIN) or not rec.get("tmux") or not transcript:
        return False
    mid = eng.unanswered_mid(rec, transcript)      # 코덱스·제미나이는 reply 도구 호출 대신 replied.json 으로 답했는지 본다
    if not mid:
        return False
    try:
        if time.time() - float((sd / "resume-at").read_text()) < 60:
            return False                 # 재시작 이어받기(RESUME_TEXT)가 막 들어갔다
    except (OSError, ValueError):
        pass
    try:
        st = json.loads((sd / "nudge.json").read_text(encoding="utf-8"))
        was, tries = str(st.get("mid") or ""), int(st.get("tries") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        was, tries = "", 0
    tries = tries + 1 if was == mid else 1
    if tries > NUDGE_TRIES:
        return False
    mst._write_json(sd / "nudge.json", {"mid": mid, "tries": tries})
    import marina_discord_bot as mb
    mb._spawn_type(str(rec["tmux"]), NUDGE_TEXT, str(rec.get("channelId") or ""), "")
    return True


def resume_unanswered(rec: dict[str, Any]) -> None:
    """턴 도중(받은 순간 뒤·턴 끝 전)에 끊긴 지 1시간 안이고, 기록이 답장 없이 끝났을 때만 이어받기를 건다(리뷰 I2).
    한 번 걸면 10분 안엔 다시 안 건다 — 연달아 재시작해도 두 번 입력되지 않게(리뷰 I3)."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    def num(name: str) -> float:
        try:
            return float((sd / name).read_text())
        except (OSError, ValueError):
            return 0.0
    turn = num("turn-at")
    if not (turn > num("stopped-at") and time.time() - turn < 3600) or time.time() - num("resume-at") < 600:
        return
    if not marina_engine.engine_of(rec).unanswered_on_resume(rec) or not rec.get("tmux"):
        return
    (sd / "resume-at").write_text(f"{time.time()}\n")
    import marina_discord_bot as mb
    mb._spawn_type(str(rec["tmux"]), RESUME_TEXT, str(rec.get("channelId") or ""), "")


GIT_SYNC_NOTES = {
    "rebased": "[마리나] 쉬는 동안 {base} 으로 rebase 함({n}커밋)",
    "dirty": "[마리나] {base} 이 {n}커밋 앞섬, 커밋 안 한 변경이 있어 rebase 안 함 — 필요하면 직접",
    "busy": "[마리나] {base} 이 {n}커밋 앞섬, 진행 중인 git 작업(rebase·merge 등)이 있어 rebase 안 함 — 필요하면 직접",
    "pushed": "[마리나] {base} 이 {n}커밋 앞섬, 이미 push 한 브랜치라 rebase 안 함 — 필요하면 직접",
    "derived": "[마리나] {base} 이 {n}커밋 앞섬, 이 브랜치에서 갈라진 브랜치·워크트리(서브에이전트 등)가 있어 rebase 안 함 — 필요하면 직접",
    "conflict": "[마리나] {base} 이 {n}커밋 앞섬, rebase 하면 충돌 예상이라 안 건드림 — 필요하면 직접 rebase",
    "gpg": "[마리나] {base} 이 {n}커밋 앞섬, 커밋 서명 설정이 켜져 있어 자동 rebase 안 함 — 필요하면 직접",
    "submodule": "[마리나] {base} 이 {n}커밋 앞섬, .gitmodules(서브모듈)가 있어 자동 rebase 안 함 — 필요하면 직접",
    "ignored": "[마리나] {base} 이 {n}커밋 앞섬, origin 쪽 변경이 로컬 ignored 파일과 겹쳐 rebase 안 함 — 필요하면 직접",
}


def take_git_sync_note(sd: Path) -> str:
    """쉬는 동안 방 브랜치를 origin 에 맞춘 기록(git-sync.json, marina_discord_idle.sync_to_origin)을 한 줄로 바꾸고 지운다. 없으면 빈 문자열."""
    p = sd / "git-sync.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        p.unlink()
        return GIT_SYNC_NOTES[str(d.get("why") or d["state"])].format(base=d.get("base") or "origin/main", n=d.get("n") or 0)
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return ""


def hook_prompt(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """사람의 입력이면 쉬는 동안 한 일(git 맞춤)을 추가 컨텍스트 한 줄로 알린다. 나머지는 _hook_prompt."""
    import marina_session as ms
    blocked = _mention_gate(payload)
    if not blocked:                          # 모도리 기록 — 새 세션에 넘기는 지시(renew)도 여기서 적는다(같은 글은 한 번)
        import marina_session as ms
        mj.record_prompt(ms._session_from_env() or {}, str(payload.get("prompt") or ""), str(payload.get("session_id") or ""))
        blocked = _renew_gate(payload)
    if blocked:
        return blocked
    out = _hook_prompt(payload)
    if is_keep_prompt(str(payload.get("prompt") or "")):
        return out
    s = ms._session_from_env()
    note = take_git_sync_note(Path(str(s["stateDir"]))) if s and s.get("stateDir") else ""
    if not note:
        return out
    hso = (out or {}).get("hookSpecificOutput") or {"hookEventName": "UserPromptSubmit"}
    hso["additionalContext"] = note + ("\n" + hso["additionalContext"] if hso.get("additionalContext") else "")
    return {"hookSpecificOutput": hso}


def _mention_gate(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """멘션 봇(@클로드·@코덱스·@제미나이)을 맨 앞에 부른 Discord 글은 방이 받지 않는다 — 그 봇이 답한다(형 2026-12-03).
    채팅·비서 방도 같다(그 방에선 봇이 디스크를 못 보게 돌린다)."""
    import marina_session as ms
    s = ms._session_from_env()
    if not s:
        return None
    import marina_mention
    why = marina_mention.gate(str(payload.get("prompt") or ""))
    return {"decision": "block", "reason": why} if why else None


def session_per_task_on(rec: dict[str, Any]) -> bool:
    """지시 하나 = 세션 하나 스위치 — ~/.marina/session-per-task.json 의 {"rooms": ["프로젝트/작업", …]}(또는 "*")에 든 방만 켜진다.
    파일이 없거나 못 읽으면 꺼짐(= 지금처럼 같은 세션)."""
    import marina_local_model as mlm
    import marina_session as ms
    if mlm.involved(rec):
        return False        # 로컬 모델 방은 세션을 갈아치우지 않는다(원래 대화를 지켜야 한다)
    try:
        rooms = json.loads((mst.marina_home() / "session-per-task.json").read_text(encoding="utf-8")).get("rooms")
        return isinstance(rooms, list) and ("*" in rooms or f"{rec.get('project')}/{rec.get('task')}" in rooms)
    except (OSError, ValueError, AttributeError):
        return False


def _renew_gate(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """채널의 새 글(지시)이면 이 세션은 글을 받지 않고(block) 마리나가 새 세션을 띄워 넘긴다(지시 하나 = 세션 하나).
    판정·갈아타기는 marina_discord_wake 가 맡는다 — 판정 정보를 못 읽거나 예외면 지금처럼 이 세션이 받는다(회귀 0)."""
    import marina_session as ms
    prompt = str(payload.get("prompt") or "")
    s = ms._session_from_env()
    if not s or not s.get("stateDir") or s.get("kind") or not marina_engine.engine_of(s).HAS_CHANNEL_PLUGIN or "<channel " not in prompt or is_keep_prompt(prompt):
        return None
    if not session_per_task_on(s) or not any(m.group(1) == str(s.get("channelId")) for m in mth._CHANNEL_TAG.finditer(prompt)) or mth.slash_command(prompt, str(s["channelId"])):
        return None                       # 방 채널 글이 없거나 슬래시 — 판정 모듈을 불러오지 않는다(훅마다 import 비용)
    try:
        import marina_discord_wake as mw
        return mw.hook_gate(s, prompt)
    except Exception:
        return None


def _hook_prompt(payload: dict[str, Any]) -> "dict[str, Any] | None":
    """받은 순간: Discord 로 온 '/compact' 는 마리나가 세션이 쉬는 순간 입력창에 직접 친다. Claude 에겐 짧게 답만 하라고."""
    import marina_session as ms
    ms._ensure_daemon_quiet()          # 지시를 받는 순간 봇이 있어야 🛑·typing 이 된다(리뷰 I3)
    s = ms._session_from_env()
    if s and s.get("stateDir") and is_keep_prompt(str(payload.get("prompt") or "")):
        if str(payload.get("prompt")).startswith(KEEPALIVE_MARK):
            try:                                  # 캐시 유지 글 — 사람이 말한 것이 아니다: turn-at 을 안 쓰고, 이 턴의 끝도 stopped-at 을 안 쓰게 시각과 함께 표시
                _keepalive_flag(Path(str(s["stateDir"]))).write_text(f"{time.time()}\n")
            except OSError:
                pass
        return None
    if s and s.get("stateDir"):                   # 턴 시작 — 안전 재시작은 턴 끝(stopped-at)까지 기다린다
        try:
            _keepalive_flag(Path(str(s["stateDir"]))).unlink()
        except OSError:
            pass
        try:
            (Path(str(s["stateDir"])) / "turn-at").write_text(f"{time.time()}\n")
        except OSError:
            pass
    if not s or s.get("kind") in mru.CHAT_KINDS or not marina_engine.engine_of(s).HAS_CHANNEL_PLUGIN:      # 채팅방(여자친구)엔 세션 명령을 열지 않는다 · 코덱스·제미나이 방은 슬래시 없음(1차 비목표)
        return None
    hit = mth.slash_command(str(payload.get("prompt") or ""), str(s["channelId"]))
    if not hit:
        return None
    mid, cmd = hit
    import marina_local_model as mlm
    if cmd != "/compact" and mlm.active(s):
        return None          # 로컬 모델 방의 /model·/effort 는 안 친다
    ms._spawn_slash(str(s.get("tmux") or ""), cmd, mid)      # 먼저 — 반응은 대기자가 단다(훅 시간 초과에 안 묶이게, 리뷰 I5)
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext":
            f"[마리나] 이 {cmd} 는 마리나가 이번 턴이 끝나는 대로 입력창에 직접 실행한다. "
            f"진행 표시(🗜️·⚙️ → ✅)도 마리나가 하니 답장도 도구도 쓰지 말고 바로 턴을 끝내라."}}


def _drop_ack_reaction(path: Path) -> None:
    """예전에 만든 상태 폴더: 도착 👀 를 끈다(실제로 받은 것만 표시, 형 결정)."""
    try:
        acc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(acc, dict) and acc.pop("ackReaction", None) is not None:
        path.write_text(json.dumps(acc, ensure_ascii=False) + "\n", encoding="utf-8")


_PLUGIN_KEYS = ("marina-discord@", "marina@")    # 분리 D: discord 는 자기 플러그인(marina-discord), 옛 설치(marina)도 허용


def _shim_choice(plugins: dict[str, Any]) -> str:
    """느린 입구가 고를 marina_session.py — 키 marina-discord@ → marina@, user 범위·최근 것, 파일이 있는 첫 설치본(입구 셸과 같은 규칙)."""
    for pre in _PLUGIN_KEYS:
        for k in [k for k in plugins if str(k).startswith(pre)]:
            es = [e for e in plugins[k] if isinstance(e, dict)] if isinstance(plugins[k], list) else []
            es.sort(key=lambda e: (e.get("scope") == "user", str(e.get("lastUpdated") or "")), reverse=True)
            for e in es[:1]:
                f = os.path.join(str(e.get("installPath") or ""), "scripts", "marina_session.py")
                if os.path.isfile(f):
                    return str(Path(f).resolve())
    return ""


def _hook_entry(fast: bool = False) -> list[str]:
    """세션이 부를 마리나 명령의 머리. 계약: hook-* 하위명령 이름·인자는 하위 호환으로만 바꾼다 — 떠 있는 세션의 옛 설정이
    새 코드를 부른다(리뷰 I7). 설치본에서 돌면 고정 입구(~/.marina/bin/marina-session-hook) — 입구가 부를 때마다
    설치 목록에서 지금 깔린 마리나를 찾으므로 새 버전을 깔면 떠 있는 세션도 재시작 없이 새 코드를 쓴다(형 요청: 재시작 걱정 줄이기).
    설치본이 아닌 곳(작업 트리·테스트)에서 돌면 예전처럼 직접 경로."""
    import marina_session as ms
    me = Path(ms.__file__).resolve()      # 설치 판정·직접 경로는 입구(marina_session.py) 기준
    home = Path(os.environ.get("MARINA_CLAUDE_HOME") or Path.home() / ".claude")
    plist = home / "plugins" / "installed_plugins.json"
    try:
        plugins = json.loads(plist.read_text(encoding="utf-8")).get("plugins") or {}
    except (OSError, ValueError, AttributeError):
        plugins = {}
    key = ""
    for k, entries in plugins.items():
        for e in entries if isinstance(entries, list) else []:
            ip = Path(str(e.get("installPath") or "/nonexistent")).resolve() if isinstance(e, dict) else None
            if str(k).startswith(_PLUGIN_KEYS) and ip and str(me).startswith(str(ip) + os.sep):
                key = str(k)
    if not key:
        return [sys.executable, str(me)]
    shim = mst.marina_home() / "bin" / "marina-session-hook"
    body = f"""#!/bin/sh
# 마리나 세션 훅 입구 — 부를 때마다 설치 목록에서 지금 깔린 마리나를 찾아 실행한다(새 버전 = 재시작 없이 적용).
# 이 파일 본문은 배포마다 바뀌면 안 된다(LaunchAgent 가 실행하는 파일 — 바뀌면 macOS 가 "백그라운드 항목이 추가됨" 알림을 띄운다).
# 바뀌는 값(마지막 폴백 파이썬·설치 경로)은 옆 파일 marina-session-hook.path 에: 1행 = 파이썬, 2행 = marina_session.py
FB_PY=""; FB_TARGET=""
if [ -f "$0.path" ]; then {{ IFS= read -r FB_PY; IFS= read -r FB_TARGET; }} < "$0.path"; fi
# 파이썬은 쓴 프로세스 것이 아니라 흔한 고정 경로부터(세션마다 다른 venv 가 공유 입구를 바꾸지 않게, 리뷰 I5)
PY=""
for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3 "$FB_PY"; do
  [ -n "$c" ] && [ -x "$c" ] && PY="$c" && break
done
# 같은 이름 설치가 여럿이면 user 범위·가장 최근 것(리뷰 I6). 키는 marina-discord@ → marina@ 순으로, 파일이 있는 첫 설치본
# (분리 D: marina 를 먼저 업데이트하면 새 marina@ 엔 이 파일이 없다 — 키 하나에 묶이면 옛 코드로 되돌아간다)
target=$("$PY" -c 'import json,os,sys
try:
    d=json.load(open(sys.argv[1]))["plugins"]
    for pre in ("marina-discord@", "marina@"):
        for k in [k for k in d if k.startswith(pre)]:
            es=[e for e in d[k] if isinstance(e, dict)]
            es.sort(key=lambda e: (e.get("scope") == "user", str(e.get("lastUpdated") or "")), reverse=True)
            for e in es[:1]:
                f=os.path.join(e["installPath"], "scripts", "marina_session.py")
                if os.path.isfile(f):
                    print(f); sys.exit(0)
except Exception:
    pass' {shlex.quote(str(plist))} 2>/dev/null)
[ -n "$target" ] || target="$FB_TARGET"
if [ -n "${{MARINA_SHIM_WHICH:-}}" ]; then echo "$target"; exit 0; fi
[ -n "$target" ] || exit 0     # 설치 목록도 폴백 경로도 비었다 — 빈 인자로 python 을 돌리지 않는다
exec "$PY" "$target" "$@"
"""
    side = shim.with_name(shim.name + ".path")
    try:
        shim.parent.mkdir(parents=True, exist_ok=True)
        if not shim.is_file() or shim.read_text() != body:
            tmp = shim.with_name(f"{shim.name}.{os.getpid()}.tmp")
            tmp.write_text(body)
            os.chmod(tmp, 0o755)
            os.replace(tmp, shim)
        side_body = f"{sys.executable}\n{me}\n"
        # 빠른 입구가 이 파일을 바로 쓰므로 지금 깔린 최신 설치본만 적는다 — 옛 설치본에서 도는 프로세스가 되돌리지 않게
        if _shim_choice(plugins) == str(me) and (not side.is_file() or side.read_text() != side_body):      # 같으면 쓰지 않는다(cmp)
            tmp = side.with_name(f"{side.name}.{os.getpid()}.tmp")
            tmp.write_text(side_body)
            os.replace(tmp, side)
    except OSError:
        return [sys.executable, str(me)]
    if not fast:
        return [str(shim)]
    quick = shim.with_name("marina-hook")
    try:
        if not quick.is_file() or quick.read_text() != _FAST_HOOK_BODY:
            tmp = quick.with_name(f"{quick.name}.{os.getpid()}.tmp")
            tmp.write_text(_FAST_HOOK_BODY)
            os.chmod(tmp, 0o755)
            os.replace(tmp, quick)
    except OSError:
        return [str(shim)]
    return [str(quick)]


# 훅 전용 빠른 입구(2026-11-09 점검) — 느린 입구는 부를 때마다 python 을 한 번 더 띄워 설치 목록을 읽는다(도구 호출마다 ~30ms × 여러 훅).
# 이쪽은 설치본 마리나가 돌 때마다 적어 두는 .path(파이썬·marina_session.py)를 바로 쓰고, 그 파일이 사라졌으면 느린 입구로 넘긴다.
# 배포(데몬 재시작)가 .path 를 새 설치본으로 고친다(데몬 기동 때 _hook_entry 를 부른다). LaunchAgent 가 부르는 파일이 아니라 본문이 바뀌어도 알림이 없다.
_FAST_HOOK_BODY = """#!/bin/sh
# 마리나 훅 빠른 입구 — 옆 파일 marina-session-hook.path 의 경로를 바로 쓴다. 없거나 사라졌으면 느린 입구(marina-session-hook)로.
D=$(dirname "$0")
if [ -f "$D/marina-session-hook.path" ]; then
  { IFS= read -r FB; IFS= read -r T; } < "$D/marina-session-hook.path"
  # 파이썬은 느린 입구와 같은 순서 — 흔한 고정 경로부터, 적힌 것(쓴 프로세스의 venv 일 수 있다)은 마지막(리뷰 I5)
  PY=""
  # CLT 파이썬을 /usr/bin 보다 먼저 — /usr/bin/python3 는 xcode-select 를 따라가는 껍데기라 Xcode 라이선스가 풀리면(업데이트) 모든 훅이 죽었다(2026-11-09)
  for c in /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Developer/CommandLineTools/usr/bin/python3 /usr/bin/python3 "$FB"; do
    [ -n "$c" ] && [ -x "$c" ] && PY="$c" && break
  done
  if [ -n "$PY" ] && [ -n "$T" ] && [ -f "$T" ]; then exec "$PY" "$T" "$@"; fi
fi
exec "$D/marina-session-hook" "$@"
"""


# 개발 방이 '다음엔 …할게' 하고 턴을 끝내 그대로 서는 것(2026-11-09 story-chat 방이 1시간 멈춤)을 Claude Code 공식 prompt 훅으로 잡는다.
# 작은 모델이 마지막 답만 보고 판정 — 큰 방 문맥을 다시 읽지 않는다. stop_hook_active 면 통과(한 턴에 한 번만 되돌린다).
# Claude Code 는 이 글을 '멈춰도 되는 조건'으로 감싸 묻는다(ok=true → 멈춤 허용) — 이중 부정으로 쓰면 작은 모델이 뒤집는다(실측 2026-11-09).
STOP_CHECK_PROMPT = """The agent is allowed to stop. This condition is MET if ANY of these is true, and NOT met only if none is:
(a) stop_hook_active is true;
(b) the agent's last message does not announce further work the agent itself is about to do (phrases like "Next I'll…", "Now I will…", "다음엔 …할게", "이제 …하겠다", or a plan whose remaining steps it owns);
(c) the last message asks the user or another room a question, or says it is waiting for a person's / another room's answer or approval, or for a running background job or agent to finish;
(d) the last message reports the work as done, blocked, or failed.
Hook input JSON (last_assistant_message is the agent's last message): $ARGUMENTS
When NOT met, give this reason: "방금 말한 다음 할 일이 남아 있다 — 턴을 끝내지 말고 지금 이어서 해라. 형이나 다른 방의 답이 필요하면 그걸 묻고 끝내라." """


# 서브에이전트가 자기 빌드·테스트를 백그라운드로 걸어 두고 '끝나면 이어가겠다' 하고 끝내면 다시 안 깨어난다(2026-11-09 homeserver ads-kt 가
# 네이티브 빌드를 걸고 쉬어 4시간 멈춤 — 지침에 금지가 있어도 지키지 않았다). 자기가 부른 에이전트를 기다리는 건 완료 알림이 깨우니 통과(2026-11-10 실측).
SUBAGENT_STOP_CHECK_PROMPT = """The subagent is allowed to stop. This condition is MET if ANY of these is true, and NOT met only if none is:
(a) stop_hook_active is true;
(b) the subagent's last message does not say that a build, test, script, shell command or other job it started itself is still running and that it will check, wait or continue later;
(c) the last message already contains that job's result (pass/fail, numbers, error), or reports the task as done, blocked or failed;
(d) the only things it is waiting for are other agents it launched (their completion wakes it up), not its own commands.
Hook input JSON (last_assistant_message is the subagent's last message; background_tasks lists in-flight background work): $ARGUMENTS
When NOT met, give this reason: "네가 건 작업이 아직 돈다고 하고 끝내려 했다 — 서브에이전트는 끝내면 다시 깨어나지 않는다. 지금 그 작업이 끝날 때까지 기다려(상태를 다시 확인) 결과까지 정리한 뒤 끝내라." """
