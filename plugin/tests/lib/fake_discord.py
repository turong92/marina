#!/usr/bin/env python3
"""테스트용 가짜 Discord REST — marina session 이 쓰는 호출만(채널·메시지·반응·역할·봇 자신).
사용: python3 fake_discord.py <dir>  → <dir>/port 에 포트를 쓰고, 받은 요청을 <dir>/log.jsonl 에 남긴다.
스위치: <dir>/fail_post 가 '403' 이면 POST 를 403 으로, '429once' 면 첫 POST 만 429. <dir>/no_chat_role 이면 chat 역할 없음.
<dir>/no_forum 이 있으면 포럼 만들기(type 15)와 포럼 글 만들기를 403 으로(커뮤니티 아닌 길드·권한 없음 흉내).
<dir>/gone 에 적힌 메시지 id 는 GET·DELETE·PUT·PATCH 모두 404. <dir>/patch_msg_fail 에 HTTP 코드(예 500)가 있으면 메시지 고치기(PATCH)만 그 코드로.
닫힌(archived) 스레드의 메시지 고치기는 400 code 50083. <dir>/forbid_delete 가 있으면 채널·스레드 DELETE 를 403 으로.
스레드(type 11)에 쓴 메시지는 고유 id 를 받는다(그 밖의 채널은 'm-sent').
<dir>/extra_tokens 에 적힌 토큰(공백 구분)도 통과 — 프로젝트별 봇 테스트용."""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

state = Path(sys.argv[1]); state.mkdir(parents=True, exist_ok=True)
TOKEN = "Bot test-token"
channels = {}
next_id = [1000]
lock = threading.Lock()
posted, nonces = {}, {}          # <dir>/unique_ids: 채널 글에 시간순 고유 id, posted.json 에 남김, enforce_nonce 흉내


def log(entry):
    with lock, open(state / "log.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj=None):
        body = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        extra = (state / "extra_tokens").read_text().split() if (state / "extra_tokens").exists() else []
        if self.headers.get("Authorization") not in [TOKEN] + ["Bot " + t for t in extra]:
            self._send(401, {"message": "401: Unauthorized"})
            return False
        return True

    def _parts(self):
        return self.path.strip("/").split("/")

    def do_GET(self):
        log({"m": "GET", "p": self.path})
        p0 = self._parts()
        if len(p0) == 2 and p0[0] == "attachments":      # CDN 모사 — 인증 없음. <dir>/attachments/<이름> 을 그대로 돌려준다
            f = state / "attachments" / p0[1]
            data = f.read_bytes() if f.is_file() else b""
            self.send_response(200 if f.is_file() else 404)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if not self._auth():
            return
        from urllib.parse import urlsplit, parse_qs
        u = urlsplit(self.path); p = u.path.strip("/").split("/"); q = parse_qs(u.query)
        mf = state / "messages.json"            # {채널ID: [메시지…]} — 테스트가 심는다
        seeded = json.loads(mf.read_text()) if mf.exists() else {}
        for k, v in posted.items():
            seeded[k] = seeded.get(k, []) + v
        if len(p) == 3 and p[0] == "guilds" and p[2] == "channels":
            with lock:
                self._send(200, list(channels.values()))
            return
        if len(p) == 3 and p[0] == "channels" and p[2] == "messages":
            after = int((q.get("after") or ["0"])[0]); limit = int((q.get("limit") or ["50"])[0])
            before = int((q.get("before") or ["0"])[0])        # before 가 있으면 그보다 오래된 것 중 가장 최근 limit 개
            rows = sorted((m for m in seeded.get(p[1], []) if int(m["id"]) > after and (not before or int(m["id"]) < before)),
                          key=lambda m: int(m["id"]))
            # Discord 처럼: after 가 있으면 그에 가까운 것부터, 없으면 **가장 최근** limit 개. 둘 다 최신이 먼저
            rows = (rows[:limit] if after else rows[-limit:])[::-1]
            self._send(200, rows); return
        if len(p) == 4 and p[0] == "channels" and p[2] == "messages":
            gone = (state / "gone").read_text().split() if (state / "gone").exists() else []
            if p[3] in gone:
                self._send(404, {"message": "Unknown Message"}); return
            hit = next((m for m in seeded.get(p[1], []) if m["id"] == p[3]), None)
            self._send(200, hit or {"id": p[3]}); return
        if len(p) == 2 and p[0] == "channels":
            cf = state / "channels.json"            # {채널ID: {...}} — 스레드의 parent_id 를 테스트가 심는다
            try:
                seeded_ch = json.loads(cf.read_text())
            except (OSError, ValueError):
                seeded_ch = {}
            with lock:
                ch = seeded_ch.get(p[1]) or channels.get(p[1])
            self._send(200, dict(ch)) if ch else self._send(404, {"message": "Unknown Channel"}); return
        if len(p) == 4 and p[0] == "guilds" and p[2:] == ["threads", "active"]:
            with lock:
                self._send(200, {"threads": [c for c in channels.values() if c.get("type") == 11]})
            return
        if p == ["users", "@me"]:
            self._send(200, {"id": "BOT1", "bot": True}); return
        if len(p) == 3 and p[0] == "guilds" and p[2] == "roles":
            roles = [{"id": p[1], "name": "@everyone"}]
            if not (state / "no_chat_role").exists():
                roles.append({"id": "R-chat", "name": "chat"})
            roles.append({"id": "R-secretary", "name": "secretary"})
            self._send(200, roles); return
        self._send(404, {"message": "404"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        ctype = self.headers.get("Content-Type") or ""
        if ctype.startswith("multipart/form-data"):
            # 첨부 업로드 — payload_json 과 파일 이름·크기만 남긴다
            from email.parser import BytesParser
            from email.policy import default as dpol
            msg = BytesParser(policy=dpol).parsebytes(b"Content-Type: " + ctype.encode() + b"\r\n\r\n" + raw)
            body = {"files": []}
            for part in msg.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if name == "payload_json":
                    body["payload"] = json.loads(part.get_content())
                else:
                    body["files"].append({"field": name, "filename": part.get_filename(),
                                          "size": len(part.get_payload(decode=True) or b"")})
        else:
            body = json.loads(raw or b"{}") if raw else {}
        log({"m": "POST", "p": self.path, "b": body, "a": self.headers.get("Authorization")})
        if not self._auth():
            return
        fp = state / "fail_post"
        mode = fp.read_text().strip() if fp.exists() else ""
        if mode == "403":
            self._send(403, {"message": "Missing Permissions"}); return
        if mode == "429once":
            fp.unlink(); self._send(429, {"message": "rate limited", "retry_after": 0.05}); return
        p = self._parts()
        if len(p) == 3 and p[0] == "channels" and p[2] == "messages":
            with lock:
                if (channels.get(p[1]) or {}).get("archived"):
                    channels[p[1]]["archived"] = False
        if len(p) == 5 and p[0] == "channels" and p[2] == "messages" and p[4] == "threads":
            if (state / "no_threads").exists():
                self._send(403, {"message": "Missing Permissions"}); return
            with lock:
                if any(c.get("type") == 11 and c.get("from_msg") == p[3] for c in channels.values()):
                    self._send(400, {"message": "A thread has already been created for this message", "code": 160004}); return
                next_id[0] += 1
                ch = {"id": str(next_id[0]), "name": body.get("name"), "type": 11, "parent_id": p[1], "from_msg": p[3]}
                channels[ch["id"]] = ch
            self._send(201, ch); return
        if len(p) == 3 and p[0] == "channels" and p[2] == "threads" and "message" in body:    # 포럼 글 = 스레드 + 첫 메시지
            if (state / "no_forum").exists():
                self._send(403, {"message": "Missing Permissions"}); return
            with lock:
                if (channels.get(p[1]) or {}).get("type") != 15:
                    self._send(400, {"message": "Only forum channels can take a message on thread create"}); return
                next_id[0] += 1
                msg = {"id": str(next_id[0]), "content": (body.get("message") or {}).get("content")}
                ch = {"id": msg["id"], "name": body.get("name"), "type": 11, "parent_id": p[1],
                      "applied_tags": list(body.get("applied_tags") or []), "first_message": msg["content"]}
                channels[ch["id"]] = ch
                posted.setdefault(ch["id"], []).append(msg)
            if (state / "lose_thread").exists():          # 글은 만들어졌는데 응답을 못 받음
                (state / "lose_thread").unlink()
                self._send(500, {"message": "lost"}); return
            self._send(201, dict(ch, message=msg)); return
        if len(p) == 3 and p[0] == "channels" and p[2] == "threads":      # 머리 메시지 없는 주제 스레드(open_thread)
            if (state / "no_threads").exists():
                self._send(403, {"message": "Missing Permissions"}); return
            with lock:
                next_id[0] += 1
                ch = {"id": str(next_id[0]), "name": body.get("name"), "type": body.get("type", 11), "parent_id": p[1]}
                channels[ch["id"]] = ch
            self._send(201, ch); return
        if len(p) == 3 and p[0] == "channels" and p[2] == "typing":
            self._send(204); return
        if len(p) == 3 and p[0] == "channels" and p[2] == "messages" and (state / "unique_ids").exists():
            src = body.get("payload") or body
            key = src.get("nonce") if src.get("enforce_nonce") and not (state / "no_nonce").exists() else None
            with lock:
                msg = nonces.get(key) if key else None
                if not msg:
                    next_id[0] += 1
                    msg = {"id": str(((int(time.time() * 1000) - 1420070400000) << 22) + next_id[0]),
                           "content": src.get("content"), "components": src.get("components"),
                           "message_reference": src.get("message_reference"), "author": {"id": "BOT1", "bot": True}}
                    posted.setdefault(p[1], []).append(msg)
                    (state / "posted.json").write_text(json.dumps(posted))
                    if key:
                        nonces[key] = msg
            if (state / "lose_reply").exists():          # 글은 올라갔는데 응답을 못 받음
                self._send(500, {"message": "lost"}); return
            self._send(200, msg); return
        if len(p) == 3 and p[0] == "channels" and p[2] == "messages":
            with lock:
                is_thread = (channels.get(p[1]) or {}).get("type") == 11
                if is_thread:
                    next_id[0] += 1
                mid = str(next_id[0]) if is_thread else "m-sent"
            self._send(200, {"id": mid, "content": body.get("content")}); return
        if len(p) == 3 and p[0] == "guilds" and p[2] == "channels":
            if body.get("type") == 15 and (state / "no_forum").exists():
                self._send(403, {"message": "Missing Permissions"}); return
            with lock:
                next_id[0] += 1
                ch = {"id": str(next_id[0]), "name": body.get("name"), "type": body.get("type", 0),
                      "parent_id": body.get("parent_id"), "guild_id": p[1],
                      "permission_overwrites": body.get("permission_overwrites") or []}
                if body.get("type") == 15:        # 포럼 태그에는 Discord 가 id 를 붙여 돌려준다
                    ch["available_tags"] = []
                    for t in body.get("available_tags") or []:
                        next_id[0] += 1
                        ch["available_tags"].append(dict(t, id=str(next_id[0])))
                channels[ch["id"]] = ch
            self._send(201, ch); return
        self._send(404, {"message": "404"})

    def do_DELETE(self):
        log({"m": "DELETE", "p": self.path})
        if not self._auth():
            return
        p = self._parts()
        if len(p) >= 4 and p[0] == "channels" and p[2] == "messages":
            gone = (state / "gone").read_text().split() if (state / "gone").exists() else []
            if p[3] in gone:
                self._send(404, {"message": "Unknown Message"}); return
            self._send(204); return
        if len(p) == 2 and p[0] == "channels":
            if (state / "forbid_delete").exists():
                self._send(403, {"message": "Missing Permissions", "code": 50013}); return
            with lock:
                ch = channels.pop(p[1], None)
            if ch is None:
                self._send(404, {"message": "Unknown Channel"}); return
            self._send(200, ch); return
        self._send(404, {"message": "404"})


    def do_PATCH(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        log({"m": "PATCH", "p": self.path, "b": body, "a": self.headers.get("Authorization")})
        if not self._auth():
            return
        pp = self._parts()
        if len(pp) == 4 and pp[0] == "channels" and pp[2] == "messages":      # 메시지 고치기
            gone = (state / "gone").read_text().split() if (state / "gone").exists() else []
            if pp[3] in gone:
                self._send(404, {"message": "Unknown Message", "code": 10008}); return
            pf = state / "patch_msg_fail"
            if pf.exists():
                self._send(int(pf.read_text().strip() or 500), {"message": "fail"}); return
            with lock:
                closed = (channels.get(pp[1]) or {}).get("archived")
            if closed:
                self._send(400, {"message": "Thread is archived", "code": 50083}); return
            self._send(200, {"id": pp[3], "content": body.get("content")}); return
        fb = (state / "forbid").read_text().split() if (state / "forbid").exists() else []
        if self._parts()[:2] in (["channels", f] for f in fb):
            self._send(403, {"message": "Missing Access", "code": 50001}); return
        with lock:
            ch = channels.get(self._parts()[-1])
            if ch is not None and ch.get("archived") and "archived" not in body and len(self._parts()) == 2 \
                    and ("applied_tags" in body or "name" in body):       # 실제 Discord: 닫힌 스레드는 archived 없이 고칠 수 없다
                self._send(400, {"message": "Thread is archived", "code": 50083}); return
            if ch is not None and len(self._parts()) == 2:      # 포럼 글의 태그·보관·이름 변경을 기억한다
                for k in ("applied_tags", "name", "topic"):
                    if k in body:
                        ch[k] = body[k]
                if "archived" in body:
                    ch["archived"] = bool(body["archived"])
        self._send(200, {"id": self._parts()[-1], "content": body.get("content"),
                         "applied_tags": (ch or {}).get("applied_tags"),
                         "thread_metadata": {"archived": bool(body.get("archived"))}})

    def do_PUT(self):
        log({"m": "PUT", "p": self.path})
        if not self._auth():
            return
        gone = (state / "gone").read_text().split() if (state / "gone").exists() else []
        if any(f"/messages/{g}/" in self.path for g in gone):
            self._send(404, {"message": "Unknown Message"}); return   # 사용자가 지운 메시지
        if "/thread-members/" in self.path and (state / "no_join").exists():
            self._send(403, {"message": "Missing Access"}); return    # 역할이 없어 채널을 못 보는 사람
        self._send(204)

srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
(state / "port").write_text(str(srv.server_address[1]))
srv.serve_forever()
