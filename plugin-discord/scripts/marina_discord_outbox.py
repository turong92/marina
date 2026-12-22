"""디코 내보내기 통 — journal 에 queue 된 줄(디코로 못 나간 것·통에 맡긴 것)을 방 안 순서대로 한 번씩 올린다.
봇 프로세스 안의 스레드(모도리 다리와 같은 모양: ensure / stop). 방마다 따로 보내 한 방의 큰 파일이 다른 방을 안 막는다.
실패는 journal.mark 가 간격을 늘려 다시 주고, 다시 해도 안 될 4xx 는 이유를 남기고 넘어간다."""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

import marina_journal as mj
import marina_room_store as mst

TICK_S = 1.0
NONCE_S = 60.0            # 디코가 같은 nonce 를 걸러 주는 창(넉넉히 짧게) — 넘었으면 채널 최근 글부터 본다
CHUNK = 2000


class Outbox:
    def __init__(self) -> None:
        self.stopping = threading.Event()
        self.busy: dict[str, threading.Thread] = {}
        self.thread: threading.Thread | None = None

    def start(self) -> "Outbox":
        self.thread = threading.Thread(target=self._loop, daemon=True, name="marina-discord-outbox")
        self.thread.start()
        return self

    def stop(self) -> None:
        self.stopping.set()

    def _loop(self) -> None:
        while not self.stopping.wait(TICK_S):
            try:
                for room, lines in self._due().items():
                    th = threading.Thread(target=self._room, args=(lines,), daemon=True)
                    self.busy[room] = th
                    th.start()
            except Exception as exc:
                sys.stderr.write(f"marina_discord_outbox: {type(exc).__name__}: {exc}\n")

    def _due(self) -> dict[str, list[dict[str, Any]]]:
        self.busy = {r: t for r, t in self.busy.items() if t.is_alive()}
        out: dict[str, list[dict[str, Any]]] = {}
        for line in mj.pending("discord", limit=200):
            if line["room"] not in self.busy:
                out.setdefault(line["room"], []).append(line)
        return out

    def drain(self) -> None:
        """지금 낼 수 있는 것을 한 번 — 호출한 스레드에서."""
        for lines in self._due().values():
            self._room(lines)

    def _room(self, lines: list[dict[str, Any]]) -> None:
        done: set[str] = set()                        # 한 카드의 뒷줄(질문 여러 개)
        for line in lines:
            if self.stopping.is_set():
                return
            if str(line["data"].get("card") or "") in done:
                continue
            try:
                posted = _send(line)
            except mst.DiscordError as exc:
                if 400 <= exc.code < 500 and exc.code not in (401, 429):   # 401 = 로그인 문제, 답을 버리지 않는다
                    _give_up(line, f"{exc.code} {exc}")
                    continue
                mj.mark("discord", line["id"], False, str(exc))
                return
            except Exception as exc:
                code = getattr(exc, "code", 0)        # multipart 업로드의 urllib HTTPError
                if isinstance(code, int) and 400 <= code < 500 and code not in (401, 429):
                    _give_up(line, f"{code} {exc}")
                    continue
                mj.mark("discord", line["id"], False, f"{type(exc).__name__}: {exc}")
                return
            card = str(line["data"].get("card") or "")
            if card:
                done.add(card)
                for i in range(1, 6):
                    sib = mj.find(key=f"q:{card}:{i}")
                    if sib:
                        mj.sent(sib["id"], posted)
            else:
                mj.sent(line["id"], posted)


def _give_up(line: dict[str, Any], why: str) -> None:
    sys.stderr.write(f"marina_discord_outbox: 줄 {line['id']}({line['kind']}) 포기 — {why[:300]}\n")
    mj.mark("discord", line["id"], True, why)


def _client(rec: dict[str, Any]) -> Any:
    import marina_session as ms
    cfg = ms.load_config()
    dc = ms.Discord(ms.read_token_file(ms.token_file(cfg, str(rec.get("project") or ""))))     # 방의 봇
    return mj.quick(dc, str(rec.get("channelId") or ""))


def _send(line: dict[str, Any]) -> str:
    """줄 하나를 올리고 디코 글 id 를 돌려준다("" = 올릴 글이 없거나 id 가 없는 것). 실패는 예외."""
    ch, data, kind = line["room"], line["data"], line["kind"]
    if line.get("discord_id"):
        return str(line["discord_id"])
    rec = next((s for s in mst.load_sessions() if str(s.get("channelId")) == ch), None)
    if rec is None:
        raise mst.DiscordError(404, "방 기록이 없어")
    if kind == "progress":
        import marina_forum
        out = marina_forum._progress_discord(rec, str(data.get("instruction") or line["reply_to"]), line["text"], strict=True)
        if not out.startswith("스레드에 남겼어"):
            raise mst.DiscordError(403, out)
        return ""
    body, mark, files = _body(rec, line)
    if body is None:
        return ""
    dc = _client(rec)
    chat = str(data.get("chat") or ch)                # 스레드에 단 답
    path = f"/channels/{chat}/messages"
    old = time.time() - line["at"] > NONCE_S          # nonce 가 못 거르는 옛 글 — 늦은 성공이 있었나
    found = _already(dc, path, line, mark) if old else ""
    nonce = mj.stamp(line["id"])
    first = found
    if found:
        pass
    elif files:
        import marina_session as ms
        import marina_share
        token = ms.read_token_file(ms.token_file(ms.load_config(), str(rec.get("project") or "")))
        ref = str((body.pop("message_reference", None) or {}).get("message_id") or "")
        made = marina_share.upload_message(dc.base, token, chat, body["content"], files, reply_to=ref)
        first = str((made or {}).get("id") or "")
    else:
        first = str((dc._req("POST", path, {**nonce, **body}) or {}).get("id") or "")
    if kind == "reply":
        for i in range(CHUNK, len(line["text"]), CHUNK):
            part = line["text"][i:i + CHUNK]
            if old and _already(dc, path, line, part):
                continue
            dc._req("POST", path, {"content": part, "allowed_mentions": {"parse": []},
                                   "nonce": f"{nonce.get('nonce', '')[:20]}.{i // CHUNK}", "enforce_nonce": True})
        done = str(data.get("done") or "")
        if done:
            _close(rec, dc, done, line["text"])
    return first


def _close(rec: dict[str, Any], dc: Any, mid: str, text: str) -> None:
    """늦게 올라간 답의 지시를 닫는다 — 실패해도 답은 이미 나갔으니 다시 보내지 않는다."""
    try:
        import marina_forum
        import marina_hooks_stop
        sd = Path(str(rec["stateDir"]))
        marina_forum.complete_post(dc, sd, mid, text)
        marina_hooks_stop.close_instruction(rec, sd, dc, mid)
    except Exception as exc:
        sys.stderr.write(f"marina_discord_outbox: 지시 {mid} 닫기 실패: {type(exc).__name__}: {exc}\n")


def _already(dc: Any, path: str, line: dict[str, Any], mark: str) -> str:
    for m in dc._req("GET", f"{path}?limit=50") or []:
        mid = str(m.get("id") or "")
        if not (mid.isdigit() and (m.get("author") or {}).get("bot")):
            continue
        at = ((int(mid) >> 22) + 1420070400000) / 1000
        shown = str(m.get("content") or "") + json.dumps(m.get("components") or [], ensure_ascii=False)
        if at >= line["at"] - 5 and mark and mark in shown and not mj.find(discord_id=mid):
            return mid
    return ""


def _body(rec: dict[str, Any], line: dict[str, Any]) -> tuple[dict[str, Any] | None, str, list[Path]]:
    """(메시지 본문, 최근 글에서 같은 것을 알아보는 조각, 첨부). 본문 None = 올릴 것 없음."""
    ch, data, kind, text = line["room"], line["data"], line["kind"], line["text"]
    sd = Path(str(rec.get("stateDir") or "/nonexistent"))
    body: dict[str, Any] = {"allowed_mentions": {"parse": []}}
    files: list[Path] = []
    mark = ""
    if kind == "owner":
        content = str(data.get("post") or "")
        if not content:
            return None, "", []
    elif kind == "reply":
        content = text[:CHUNK]
        files = [Path(f) for f in line["files"] if Path(f).is_file()][:10]
        ref = str(line["reply_to"] or "")
        real = mj.real_id(ref) if ref else None
        ref = ref if real is None else real
        if re.fullmatch(r"\d{1,25}", ref):
            body["message_reference"] = {"message_id": ref, "fail_if_not_exists": False}
    elif kind == "terminal":
        content = text.split("\n터미널에서 열기: ")[0]
        body["components"] = [{"type": 1, "components": [
            {"type": 2, "style": 5, "label": "터미널에서 열기", "url": str(data.get("url") or "")}]}]
    elif kind == "perm":
        token = str(data.get("token") or "")
        pf = sd / f"perm-{token}.json"
        content = text
        if data.get("closed") or not pf.exists() or (sd / f"perm-{token}.answer").exists():
            content = f"{text}\n-# {data.get('answer') or '넘어감 — 터미널에서 결정'}"      # 끝난 요청 — 누를 수 없게 한 줄
        elif data.get("options"):
            body["components"] = [{"type": 1, "components": [
                {"type": 2, "style": 3, "label": "허용", "custom_id": f"mperm:a:{ch}:{token}"},
                {"type": 2, "style": 4, "label": "거부", "custom_id": f"mperm:d:{ch}:{token}"}]}]
            mark = f"mperm:a:{ch}:{token}"
    elif kind == "question":
        import marina_discord_ask as ask
        st = ask._load(sd) or {}
        card = str(data.get("card") or "")
        if str(st.get("msg")) == card and any(a is None for a in st.get("answers") or []) and not data.get("closed"):
            return {"flags": 1 << 15, "components": ask.render(ch, st), **body}, "", []
        rows = [mj.find(key=f"q:{card}:{i}") for i in range(1, 6)]
        content = "\n".join(f"❓ {r['text']} → {r['data'].get('answer') or '답 없이 닫힘'}" for r in rows if r)
    else:
        return None, "", []
    content = content[:CHUNK]
    body["content"] = content
    return body, mark or content, files


def ensure(outbox: "Outbox | None") -> "Outbox | None":
    """켜진 방이 있으면 띄운다(이미 떠 있으면 그대로) — 봇이 주기적으로 부른다."""
    if not mj.enabled_rooms():
        return outbox
    if outbox is not None and outbox.thread is not None and outbox.thread.is_alive():
        return outbox
    return Outbox().start()


def drain() -> None:
    Outbox().drain()
