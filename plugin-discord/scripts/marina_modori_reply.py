"""모도리 앱에서 마리나 방에 답하기(형 2026-12-21 '앱 자체에서 못 해?' → '모도리 채팅으로 전달').

모도리 허브의 비서(맥미니에서 도는 claude)가 형 말을 받아 이 세 명령을 부른다:
- `marina session asks [--json]`     답을 기다리는 질문 카드(방·카드 id·질문 번호·선택지) 목록
- `marina session answer <방> <질문> <고를 것|--text 글> [--msg 카드id]`  Discord 질문 버튼을 누른 것과 같은 길(ask.answer)
- `marina session tell <방> <글>`     형 글을 개발 방에 지시로 넣는다 — Discord 채널에 '📱 형(모도리)' 한 줄을 올리고 그 글에 답하게 한다

방 세션 안(DISCORD_STATE_DIR 있음)에서는 answer·tell 을 막는다. 같은 OS 사용자라 `env -u` 로 우회되는 실수 막기일 뿐 경계는 아니다 —
그래서 채팅방·비서·로비(남의 말이 섞이는 방)엔 tell 을 안 받고, 개발 방만 받는다.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import marina_session as ms
import marina_journal as mj
import marina_room_store as mst
from marina_discord_wake import MODORI_TELL_MARK as TELL_MARK      # Discord 줄 머리 — 깨우기·새 세션 갈아타기(wake._tag)가 이 봇 글을 형 글로 되돌린다

TELL_MAX = 1200          # room-send 와 같은 상한 — 넘으면 자르지 않고 거절
TELL_WAIT_S = 80.0       # 떠 있는 클로드 방이 쉬길 기다리는 최대 — 부르는 쪽 Bash 제한(120초) 안에 끝나 실패 표시까지 하게
TELL_BUSY_AFTER_S = 40.0     # 그래도 바쁘면 빈 입력창에 친다 — 클로드는 일하는 중 친 글을 대기열로 받는다
TELL_NOTE_ON = ("[마리나] 위 글은 형이 모도리 앱에서 보낸 지시야(모도리 비서가 전달). "
                "형 지시로 처리하고 답은 평소처럼 reply 도구로 이 채널(chat_id={ch}, reply_to={mid})에.")
TELL_NOTE = ("[마리나] 위 글은 형이 모도리 앱에서 보낸 지시야(모도리 비서가 전달, Discord 채널에도 같은 글이 올라가 있어). "
             "형 지시로 처리하고 답은 평소처럼 Discord reply 로 이 채널(chat_id={ch}, reply_to={mid})에.")
DONE_WORDS = ("골랐어", "다 골랐어")


def _guard() -> None:
    if os.environ.get("DISCORD_STATE_DIR"):
        raise mst.SessionError("방 세션 안에서는 못 써 — 형이 모도리에서 쓴 글을 전달하는 명령이야(방끼리는 room-send)")


def _name(rec: dict[str, Any]) -> str:
    return f"{rec.get('project')}/{rec.get('task')}"


def _find(ref: str) -> dict[str, Any]:
    import marina_discord_roomsend as mrs
    return ms.find_session(mrs.room_alias(ref))


def _owner(rec: dict[str, Any]) -> str:
    """형의 Discord id — 개발 프로젝트 allow 목록(mb.owner_ids) 중 이 방 채널 허용 목록에 있는 사람. 허용 목록이 있는데 형이 없으면 거절(남의 이름으로 답하지 않게)."""
    import marina_discord_bot as mb
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    try:
        allow = [str(a) for a in json.loads((sd / "access.json").read_text(encoding="utf-8"))["groups"][str(rec.get("channelId"))].get("allowFrom") or []]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        allow = []
    try:
        owners = mb.owner_ids(ms.load_config())
    except mst.SessionError:
        owners = []
    if not allow:                          # 빈 허용 목록 = 누구나(ask._allowed 와 같다)
        return owners[0] if owners else ""
    hit = next((o for o in owners if o in allow), "")
    if not hit:
        raise mst.SessionError(f"{_name(rec)}: 형이 이 방 허용 목록에 없어 — 남의 이름으로 답하지 않아")
    return hit


def pending_asks(items: "list[dict[str, Any]] | None" = None) -> list[dict[str, Any]]:
    """답이 덜 모인 질문 카드 — 방마다 question.json 하나. 다 답한 카드는 뺀다. 'msg' 는 answer --msg 로 넘길 카드 id."""
    import marina_discord_ask as ask
    out = []
    for rec in (ms.load_sessions() if items is None else items):
        st = ask._load(Path(str(rec.get("stateDir") or "/nonexistent")))
        if not st or not st.get("msg"):
            continue
        answers = list(st.get("answers") or [])
        if answers and all(a is not None for a in answers):
            continue
        qs = []
        for i, q in enumerate(st["questions"]):
            done = i < len(answers) and answers[i] is not None
            qs.append({"n": i + 1, "question": str(q.get("question") or ""), "multi": bool(q.get("multiSelect")), "answered": done,
                       "options": [str(o.get("label") or "") for o in ask._opts(q)],
                       "details": [str(o.get("description") or "") for o in ask._opts(q)]})
        out.append({"room": _name(rec), "msg": str(st["msg"]), "questions": qs})
    return out


def _picks(q: dict[str, Any], pick: str) -> list[int]:
    """'2' · '2,3' · '라벨' · '라벨1, 라벨2' → 0부터 센 번호. 라벨 전체가 맞으면 쉼표가 들어 있어도 하나로 본다.
    숫자는 번호로만 본다(범위 밖이면 거절). 못 맞추면 SessionError(어떤 선택지가 있는지 같이)."""
    import marina_discord_ask as ask
    labels = [str(o.get("label") or "") for o in ask._opts(q)]
    menu = " / ".join(f"{i + 1}. {l}" for i, l in enumerate(labels))
    pick = pick.strip()
    parts = [pick] if pick in labels else [p.strip() for p in pick.split(",")]
    out = []
    for part in parts:
        if part.isascii() and part.isdigit():
            if not 1 <= int(part) <= len(labels):
                raise mst.SessionError(f"{part}번 선택지는 없어 — 선택지: {menu}")
            out.append(int(part) - 1)
            continue
        hit = [i for i, l in enumerate(labels) if l == part] or [i for i, l in enumerate(labels) if part and part in l]
        if len(hit) != 1:
            raise mst.SessionError(f"'{part}' 를 못 골랐어 — 선택지: {menu}")
        out.append(hit[0])
    return out


def answer(ref: str, n: int, pick: str = "", text: "str | None" = None, msg: str = "", verified: bool = False) -> str:
    """질문 카드 n번(1부터)에 답한다 — Discord 버튼과 같은 ask.answer 를 형의 id 로 부른다. msg(asks 가 준 카드 id)를 주면
    그 사이 카드가 바뀌었을 때 옛 번호가 새 질문에 들어가지 않는다. 성공 문구가 아니면 SessionError."""
    import marina_discord_ask as ask
    _guard()
    rec = _find(ref)
    st = ask._load(Path(str(rec.get("stateDir") or "/nonexistent")))
    if not st or not st.get("msg"):
        raise mst.SessionError(f"{_name(rec)}: 지금 답할 질문이 없어")
    if msg and str(st["msg"]) != str(msg):
        raise mst.SessionError(f"{_name(rec)}: 그 사이 질문이 바뀌었어 — asks 로 다시 보고 골라")
    if not 1 <= n <= len(st["questions"]):
        raise mst.SessionError(f"{_name(rec)}: 질문은 1~{len(st['questions'])}번이야")
    if text is not None and pick.strip():
        raise mst.SessionError("고를 것과 --text 중 하나만 줘")
    if text is None and not pick.strip():
        raise mst.SessionError("고를 것(번호·이름)이나 --text 를 줘")
    picks = None if text is not None else _picks(st["questions"][n - 1], pick)
    try:
        user = _owner(rec)
    except mst.SessionError:
        if not verified:
            raise
        user = ""
    out = ask.answer(str(rec.get("channelId")), user, n - 1, picks=picks, text=text, message=str(msg or st["msg"]), verified=verified)
    if not out.startswith(DONE_WORDS):
        raise mst.SessionError(f"{_name(rec)}: {out}")
    return out


def _channel_tag(ch: str, mid: str, body: str) -> str:
    """다른 Discord 글과 같은 <channel …> 태그 한 줄(입력창에선 줄바꿈이 전송) — 방 훅이 '터미널 턴'으로 오판하지 않게
    (권한·질문 버튼이 Discord 로 가고 reply_to 추정이 이 글에 붙는다). new_task_first_prompt 와 같은 모양."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    body = re.sub(r"(?i)<(/?channel)", "<\u200b\\1", body)
    # 머리의 📱+글 id 는 코덱스·제미나이 전달 확인 표식(첫 따옴표 앞까지)이 다른 Discord 글과 겹치지 않게(재리뷰 I5)
    return (f'📱 {mid} <channel source="plugin:discord:discord" chat_id="{ch}" message_id="{mid}" user="형" ts="{ts}"> {body} </channel> '
            + (TELL_NOTE_ON if mj.enabled(ch) else TELL_NOTE).format(ch=ch, mid=mid))


def _put(rec: dict[str, Any], name: str, text: str) -> str:
    """떠 있는 클로드 방은 쉬는 순간(40초 넘게 바쁘면 바빠도) 직접 친다 — room_send 의 떼어 둔 `type` 은 허용 머리말만 쳐서
    이 글이 조용히 사라진다(리뷰 C1). 잠든 방·코덱스·제미나이는 room_send 와 같은 _deliver. 치는 사이 방이 꺼졌으면 깨워 넣는다."""
    import marina_discord_roomsend as mrs
    import marina_discord_slash as mds
    import marina_discord_wake as mw
    import marina_engine
    tmux = str(rec.get("tmux") or "")
    if ms.tmux_alive(tmux) and not marina_engine.engine_of(rec).PUT_IN_LOCK:
        if mds.run_slash(tmux, text, str(rec["channelId"]), "", settle=0.5, timeout=TELL_WAIT_S,
                         return_after_type=True, busy_after=TELL_BUSY_AFTER_S):
            for i in range(mw.SAY_CHECK_TRIES):        # put_text 와 같은 확인 — 입력창에 남았으면 '들어갔다'고 하지 않는다
                if not mw._left_in_input(tmux, text):
                    return "delivered"
                if i + 1 < mw.SAY_CHECK_TRIES:
                    time.sleep(mw.SAY_CHECK_GAP)
            return "typed"
        if ms.tmux_alive(tmux):
            raise mst.SessionError(f"{name}: {int(TELL_WAIT_S)}초 동안 입력창에 못 넣었어(권한·선택 창이 떠 있음)")

    def _still_asleep() -> None:
        # 잠금을 얻기 전에 다른 쪽(깨우기·갈아타기)이 클로드 방을 띄웠으면 _deliver 가 떼어 둔 `type` 으로 넘기고, 그건 이 글을
        # 허용 머리말이 아니라며 조용히 버린다(3차 리뷰 I2) — 거짓 '대기열' 대신 실패로 알린다
        if ms.tmux_alive(tmux) and not marina_engine.engine_of(rec).PUT_IN_LOCK:
            raise mst.SessionError(f"{name}: 방이 방금 떠서 못 넣었어 — 잠시 뒤 다시 보내")
    return mrs._deliver(rec, name, text, before=_still_asleep, wake=True)


def _waiting_on_owner(rec: dict[str, Any]) -> str:
    """방이 형 답(질문 카드·권한 요청)을 기다리는 중이면 그 이유 — 그때 친 글은 몇 시간 대기열에 묵는다(재리뷰 I4). renew._busy_reason 과 같은 기준."""
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    if (sd / "question.json").exists():
        return "질문 카드가 떠 있어 — 먼저 asks·answer 로 답해"
    if any(not f.with_suffix(".answer").exists() for f in sd.glob("perm-*.json")):
        return "권한 요청이 떠 있어 — Discord 에서 허용·거부를 먼저 눌러"
    return ""


def _flat(message: str) -> str:
    return "".join(c for c in " ".join(str(message).split()) if c.isprintable())


def compose(sd: Path, name: str, text: str, tail: str = "", into: "Path | None" = None) -> str:
    """입력창에 칠 한 줄 — 줄바꿈이 전송이라, 여러 줄이거나 긴 글은 방 상태 폴더 inbox 파일에 두고 경로를 알린다."""
    body = _flat(text)
    if "\n" in str(text).strip() or len(body) > TELL_MAX:
        f = (into or sd / "inbox") / f"modori-{name}.txt"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.unlink(missing_ok=True)
        f.write_text("".join(c for c in str(text) if c.isprintable() or c in "\n\t"), encoding="utf-8")
        body = f"{body[:200]}… — 긴 글(여러 줄)이라 전체를 파일에 뒀어. 먼저 읽고 그대로 처리해: {f}"
    return re.sub(r"(?i)<(/?channel)", "<\u200b\\1", body + tail)


def tell(ref: str, message: str, journal_id: int = 0, long: bool = False, tail: str = "",
         origin: str = "modori", files: "list[str] | None" = None) -> str:
    """형 글을 개발 방에 넣는다. Discord 채널에 '📱 형(모도리)' 한 줄을 올리고(방 봇 토큰 — 봇 글은 방 플러그인이 안 받아 두 번 안 간다)
    그 글 id 를 <channel> 태그에 붙여 넣는다. journal_id(모도리에서 온 기록 줄)에는 그 글 id 를 잇는다.
    long(모도리 다리): 길이·줄바꿈 제한 없이 — compose 가 파일로 돌리고 Discord 줄은 2000자에서 자른다. tail 은 첨부 안내. 못 넣으면 그 줄을 '⚠️ 전달 못 함'으로 고친다. started | delivered | queued | typed."""
    import marina_discord_renew as mrn
    import marina_hooks_turn as mht
    import marina_discord_roomsend as mrs
    _guard()
    rec = _find(ref)
    name = _name(rec)
    if not (mst._is_dev_room(rec) or mj.owner_chat(rec)):
        raise mst.SessionError(f"{name} 은 개발 방이 아니야 — tell 은 개발 방만(채팅방은 Discord 에서)")
    body = _flat(message)
    if not body:
        raise mst.SessionError("보낼 글이 비었어")
    if len(body) > TELL_MAX and not long:
        raise mst.SessionError(f"글이 너무 길어({len(body)}자 > {TELL_MAX}) — 나눠서 보내")
    ch = str(rec.get("channelId") or "")
    if not ch or not Path(str(rec.get("stateDir") or "/nonexistent")).is_dir():
        raise mst.SessionError(f"{name}: 채널이나 상태 폴더가 없는 방이야")
    if ms.tmux_alive(str(rec.get("tmux") or "")):
        busy = _waiting_on_owner(rec)
        if busy:
            raise mst.SessionError(f"{name}: {busy}")
    line = TELL_MARK + body
    if long:
        sd, stem = Path(str(rec["stateDir"])), str(journal_id or int(time.time() * 1000))
        import marina_local_model as mlm
        into = mlm.drop_dir(rec)
        body = compose(sd, stem, str(message).strip(), tail, into)
        # 디코 글에도 파일 경로를 남긴다 — 깨우기·새 세션 갈아타기·fetch_messages 는 디코에서 다시 읽는다
        full = into / f"modori-{stem}.txt"
        extra = (f"\n[전체 글 파일 — 먼저 읽어: {full}]" if str(full) in body else "") + (f"\n{tail.strip()}" if tail.strip() else "")
        line = ((TELL_MARK + str(message).strip())[:max(0, 2000 - len(extra))] + extra)[:2000]
    row = None
    if mj.enabled(ch):      # 켜진 방 — 기록 먼저, 디코에는 통이 올린다. 방에는 시간순 숫자 id 로 넣는다
        mid = mj.new_mid()
        row = journal_id or mj.record(ch, "owner", key=f"t:{mid}", text=str(message).strip(), origin=origin, files=files or [])
    if row is None:         # 꺼진 방(또는 기록 고장) — 디코에 먼저
        dc = ms.Discord(ms.read_token_file(ms.token_file(ms.load_config(), str(rec.get("project") or ""))))
        r = dc._req("POST", f"/channels/{ch}/messages", {"content": line, "allowed_mentions": {"parse": []}})
        mid = str((r or {}).get("id") or "") if isinstance(r, dict) else ""
        if not mid:
            raise mst.SessionError(f"{name}: Discord 에 글을 못 올렸어 — 방에 안 넣었어")
        if journal_id:
            mj.link(journal_id, discord_id=mid)
    tag = _channel_tag(ch, mid, body)
    if row is not None:
        mj.annotate(row, mid=mid, tag=tag, post=line)
        mj.bind_mid(mid, row)
        mj.queue(row, TELL_WAIT_S + 60)       # 넣기가 끝날 때까지 통은 기다린다 — 실패 표시로 올릴 수 있게
        if mht.session_per_task_on(rec):          # 원문 파일은 새 세션으로 갈아타는 방만 쓴다
            mrn.keep_raw(Path(str(rec["stateDir"])), mid, tag)
    try:
        how = _put(rec, name, tag)
    except Exception as exc:
        failed = f"⚠️ 전달 못 함 — {line}"[:2000]
        posted = mid if row is None else mj.real_id(mid)
        if not posted:
            mj.annotate(row, post=failed)           # 아직 안 올라갔다 — 통이 실패 표시로 올린다
        else:
            try:
                dc = ms.Discord(ms.read_token_file(ms.token_file(ms.load_config(), str(rec.get("project") or ""))))
                mj.quick(dc, ch)._req("PATCH", f"/channels/{ch}/messages/{posted}", {"content": failed})
            except mst.SessionError:
                pass
        if row is not None:
            mj.queue(row)
            mrn.drop_raw(Path(str(rec["stateDir"])), [mid])
        raise mst.SessionError(f"{name}: 방에 못 넣었어 — {exc}") if not isinstance(exc, mst.SessionError) else exc
    import marina_discord_wake as mw
    import marina_engine
    if row is not None:
        mj.queue(row)
        if marina_engine.engine_name(rec) != "claude":      # 클로드 방은 새 세션 훅(hook_gate)이 지운다
            mrn.drop_raw(Path(str(rec["stateDir"])), [mid])
    import marina_local_model as mlm
    if how == "started" or marina_engine.engine_name(rec) != "claude" or mlm.active(rec):   # 확실히 넣은 글 — 깨우기 뒤 살피기·코덱스 전달이 또 넣지 않게
        try:
            done = list(mw._woke(rec).get("delivered") or [])
            mw._save_woke(Path(str(rec["stateDir"])), delivered=(done + [mid])[-50:])
        except OSError:        # 이미 들어간 글이다 — '전달 못 함'으로 알리면 형이 두 번 시킨다
            pass
    mrs.append_room_event(mst.marina_home(), {"ts": time.time(), "type": "modori-tell", "to": name, "body": body, "how": how, "mid": mid})
    return how


def cli_asks(a: Any) -> None:
    rows = pending_asks()
    if getattr(a, "json", False):
        print(json.dumps(rows, ensure_ascii=False))
        return
    if not rows:
        print("답을 기다리는 질문이 없어")
        return
    for r in rows:
        for q in r["questions"]:
            mark = " (답함)" if q["answered"] else (" (여러 개 고를 수 있음)" if q["multi"] else "")
            print(f"{r['room']} · 질문 {q['n']}{mark} [카드 {r['msg']}]: {q['question']}")
            for i, o in enumerate(q["options"]):
                print(f"    {i + 1}. {o}")


def cli_answer(a: Any) -> None:
    print(answer(a.ref, a.n, " ".join(a.pick), text=a.text, msg=a.msg))


def cli_tell(a: Any) -> None:
    from marina_discord_wake import _cli_path
    _cli_path()
    how = tell(a.ref, " ".join(a.text))
    what = {"started": "잠들어 있어서 이 글로 깨웠어", "delivered": "입력창에 넣었어", "queued": "바빠서 대기열에 넣었어(쉬는 순간 읽어)",
            "typed": "입력창에 쳤지만 들어갔는지 확인하지 못했어"}.get(how, how)
    print(f"✓ {a.ref} 에 {what}")
