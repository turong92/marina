"""Discord REST — Discord 클래스·카테고리·포럼·자료실 찾기/만들기·관제 읽기(marina_session 에서 옮김, E5-2)"""
from __future__ import annotations

from typing import Any
import datetime
import json
import marina_engine
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import marina_room_rules as mru


CHAT_PROJECT = "chat"


class Discord:
    def __init__(self, token: str, base: str | None = None):
        import marina_session as ms
        self.token = token
        self.quick = 0.0     # >0 이면 이 초 안에 한 번, 못 닿으면 이 객체의 다음 호출은 바로 실패(marina_journal.quick)
        self.down = ""
        self.base = (base or os.environ.get("MARINA_DISCORD_API") or mru.API_DEFAULT).rstrip("/")

    def _req(self, method: str, path: str, body: Any = None) -> Any:
        import marina_room_store as mst
        import marina_session as ms
        def unreachable(msg: str) -> Exception:      # 디코 자체에 못 닿음 — 내보내기 통이 줄 탓으로 세지 않는다
            exc = mst.SessionError(msg)
            exc.unreachable = True
            return exc
        if self.down:
            raise unreachable(self.down)
        hit = re.match(r"/channels/(\d+)", path)
        if hit and mst.no_channel(hit.group(1)):
            raise mst.DiscordError(404, "채널 없이 만든 방이야")
        if not self.token:
            raise mst.SessionError("Discord 설정이 없어")
        data = None if body is None else json.dumps(body).encode()
        limit = float(os.environ.get("MARINA_DISCORD_TIMEOUT") or 15)
        if self.quick:
            limit = min(limit, self.quick)
        for attempt in range(4):
            req = urllib.request.Request(self.base + path, data=data, method=method, headers={
                "Authorization": f"Bot {self.token}",
                "Content-Type": "application/json",
                "User-Agent": "DiscordBot (https://github.com/sumin/marina, 1)",
            })
            try:
                with urllib.request.urlopen(req, timeout=limit) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                raw = exc.read() or b"{}"
                if exc.code == 429 and attempt < 3:
                    try:
                        wait = float(json.loads(raw).get("retry_after", 1))
                    except (ValueError, AttributeError):
                        wait = 1.0
                    if not self.quick or wait <= self.quick:
                        time.sleep(min(max(wait, 0.0), 10.0))
                        continue
                raise mst.DiscordError(exc.code, mst._explain(exc.code, method, path))
            except urllib.error.URLError as exc:
                self.down = f"Discord 에 연결하지 못했어: {exc.reason}" if self.quick else ""
                raise unreachable(f"Discord 에 연결하지 못했어: {exc.reason}")
            except OSError as exc:      # 응답 대기 중 타임아웃·연결 끊김은 URLError 가 아니다
                self.down = f"Discord 응답을 받지 못했어: {exc}" if self.quick else ""
                raise unreachable(f"Discord 응답을 받지 못했어: {exc}")
        raise mst.DiscordError(429, "Discord 가 계속 요청을 늦추라고 해(429) — 잠시 뒤 다시 해")

    def list_channels(self, guild: str) -> list[dict[str, Any]]:
        return self._req("GET", f"/guilds/{guild}/channels") or []

    def create_category(self, guild: str, name: str, overwrites: list[dict[str, Any]] | None = None) -> str:
        body: dict[str, Any] = {"name": name, "type": 4}
        if overwrites is not None:
            body["permission_overwrites"] = overwrites
        return str(self._req("POST", f"/guilds/{guild}/channels", body)["id"])

    def me(self) -> str:
        return str(self._req("GET", "/users/@me")["id"])

    def list_roles(self, guild: str) -> list[dict[str, Any]]:
        return self._req("GET", f"/guilds/{guild}/roles") or []

    def create_text_channel(self, guild: str, name: str, parent: str, topic: str = "") -> str:
        body: dict[str, Any] = {"name": name, "type": 0, "parent_id": parent}
        if topic:
            body["topic"] = topic
        return str(self._req("POST", f"/guilds/{guild}/channels", body)["id"])

    def create_forum(self, guild: str, name: str, parent: str, topic: str, tags: "tuple[str, ...]") -> dict[str, Any]:
        """포럼 채널(type 15) — 태그는 만들 때 같이 정한다. 돌려주는 채널에 Discord 가 붙인 태그 id 가 들어 있다."""
        return self._req("POST", f"/guilds/{guild}/channels", {
            "name": name, "type": 15, "parent_id": parent, "topic": topic,
            "available_tags": [{"name": t} for t in tags]}) or {}

    def delete_channel(self, cid: str) -> None:
        self._req("DELETE", f"/channels/{cid}")

    def add_reaction(self, cid: str, mid: str, emoji: str) -> None:
        self._req("PUT", f"/channels/{cid}/messages/{mid}/reactions/{urllib.parse.quote(emoji)}/@me")

    def remove_reaction(self, cid: str, mid: str, emoji: str) -> None:
        self._req("DELETE", f"/channels/{cid}/messages/{mid}/reactions/{urllib.parse.quote(emoji)}/@me")

    def send_message(self, cid: str, content: str) -> None:
        # 본문의 @everyone·역할 멘션이 서버 알림이 되지 않게(로비 리뷰 L1)
        self._req("POST", f"/channels/{cid}/messages", {"content": content, "allowed_mentions": {"parse": []}})

    def post_panel(self, cid: str, content: str, components: list[dict[str, Any]]) -> str:
        """버튼이 달린 메시지를 올리고 ID 를 돌려준다(고정 패널용)."""
        r = self._req("POST", f"/channels/{cid}/messages",
                      {"content": content, "components": components, "allowed_mentions": {"parse": []}})
        return str((r or {}).get("id") or "")

    def edit_panel(self, cid: str, mid: str, content: str, components: list[dict[str, Any]]) -> None:
        self._req("PATCH", f"/channels/{cid}/messages/{mid}", {"content": content, "components": components})

    def post_message(self, cid: str, content: str) -> str:
        """send_message 와 같되 메시지 ID 를 돌려준다."""
        r = self._req("POST", f"/channels/{cid}/messages", {"content": content, "allowed_mentions": {"parse": []}})
        return str((r or {}).get("id") or "")

    def pin(self, cid: str, mid: str) -> None:
        self._req("PUT", f"/channels/{cid}/pins/{mid}")

    def message_exists(self, cid: str, mid: str) -> bool:
        import marina_room_store as mst
        import marina_session as ms
        try:
            self._req("GET", f"/channels/{cid}/messages/{mid}")
            return True
        except mst.DiscordError as exc:
            if exc.code == 404:
                return False
            raise


    def get_messages(self, cid: str, after: str, limit: int = 100, pages: int = 3) -> list[dict[str, Any]]:
        """after 뒤의 글(가까운 것부터)을 오래된 것부터 — 한 쪽 limit 개, 꽉 차면 최대 pages 쪽까지."""
        out: list[dict[str, Any]] = []
        for _ in range(pages):                       # 한 쪽이 꽉 차면 그 뒤를 한 쪽 더(Discord 는 after 에 가까운 것부터 limit 개)
            rows = self._req("GET", f"/channels/{cid}/messages?after={urllib.parse.quote(str(after))}&limit={int(limit)}") or []
            rows = sorted((r for r in rows if isinstance(r, dict) and str(r.get("id") or "").isdigit()), key=lambda r: int(r["id"]))
            out += rows
            if len(rows) < int(limit):
                break
            after = str(rows[-1]["id"])
        return out

    def get_message(self, cid: str, mid: str) -> dict[str, Any]:
        return self._req("GET", f"/channels/{cid}/messages/{mid}") or {}


def ensure_category(dc: Discord, cfg: dict[str, Any], project: str) -> str:
    """프로젝트 카테고리 ID. 저장된 ID 가 Discord 에 없으면(직접 지움) 새로 만들고 discord.json 을 고친다."""
    import marina_room_store as mst
    import marina_session as ms
    pc = mst.project_config(cfg, project)
    cid = str(pc.get("categoryId") or "")
    if cid and any(str(c.get("id")) == cid and c.get("type") == 4 for c in dc.list_channels(cfg["guildId"])):
        return cid
    cid = dc.create_category(cfg["guildId"], project.upper())
    pc["categoryId"] = cid
    mst.save_config(cfg)
    return cid


def ensure_codex_category(dc: Discord, cfg: dict[str, Any]) -> str:
    """코덱스 방 카테고리(기본 chat-bot) ID. 저장된 ID 가 Discord 에 없으면 새로 만들고 discord.json 의 "codex" 에 적는다."""
    import marina_room_store as mst
    import marina_session as ms
    import marina_codex
    cc = marina_codex.codex_cfg(cfg)
    cid = str(cc.get("categoryId") or "")
    if cid and any(str(c.get("id")) == cid and c.get("type") == 4 for c in dc.list_channels(cfg["guildId"])):
        return cid
    cc["categoryId"] = dc.create_category(cfg["guildId"], cc["category"])
    cfg["codex"] = cc
    mst.save_config(cfg)
    return str(cc["categoryId"])


_VIEW = 1 << 10


_TALK = _VIEW | (1 << 11) | (1 << 16) | (1 << 15) | (1 << 14) | (1 << 6)   # 보기·쓰기·기록·첨부·링크·반응


def ensure_chat_category(dc: Discord, cfg: dict[str, Any], project: str = CHAT_PROJECT) -> tuple[str, bool]:
    """채팅 프로젝트의 카테고리(이름 = 프로젝트.upper(), 역할 = 프로젝트 이름 — 기본 'chat' 은 CHAT·chat). 채팅 채널은 허용 목록이 비어 '보이면 명령 가능'이므로 서버 기본값에 기대지 않고
    만들 때부터 @everyone 을 막고 봇·chat 역할만 연다(봇에 역할 관리 권한이 없어도 생성 시엔 된다).
    돌려주는 bool = chat 역할을 찾아 열었는지."""
    import marina_room_store as mst
    import marina_session as ms
    pc = cfg["projects"][project]
    cid = str(pc.get("categoryId") or "")
    guild = str(cfg["guildId"])
    role = next((str(r["id"]) for r in dc.list_roles(guild) if r.get("name") == project), "")
    found = next((c for c in dc.list_channels(guild) if cid and str(c.get("id")) == cid and c.get("type") == 4), None)
    if found:
        ow = {str(o.get("id")): o for o in found.get("permission_overwrites") or []}
        if not int((ow.get(guild) or {}).get("deny") or 0) & _VIEW:
            raise mst.SessionError(f"{project.upper()} 카테고리가 @everyone 에게 보여 — Discord 에서 {project.upper()} 카테고리 권한의 "
                               "@everyone '채널 보기'를 끄거나, 카테고리를 지우면 막힌 채로 새로 만들어")
        return cid, bool(role) and bool(int((ow.get(role) or {}).get("allow") or 0) & _VIEW)
    ow = [{"id": guild, "type": 0, "allow": "0", "deny": str(_VIEW)},       # @everyone 역할 ID = 서버 ID
          {"id": dc.me(), "type": 1, "allow": str(_TALK), "deny": "0"}]
    if role:
        ow.append({"id": role, "type": 0, "allow": str(_TALK), "deny": "0"})
    cid = dc.create_category(guild, project.upper(), ow)
    pc["categoryId"] = cid
    mst.save_config(cfg)
    return cid, bool(role)


ARCHIVE_CHANNEL = "자료실"


ARCHIVE_TOPIC = "대화방에서 받은 결과물을 모아 두는 곳 — 여기선 대화하지 않아. 검색 → 미디어/파일 탭으로 모아 보기"


def _ensure_archive_in(dc: Discord, cfg: dict[str, Any], holder: dict[str, Any], category: str) -> str:
    import marina_room_store as mst
    import marina_session as ms
    cid = str(holder.get("archiveChannelId") or "")
    if cid and cid in channel_ids(dc, str(cfg["guildId"])):
        return cid
    cid = dc.create_text_channel(str(cfg["guildId"]), ARCHIVE_CHANNEL, category, ARCHIVE_TOPIC)
    holder["archiveChannelId"] = cid
    mst.save_config(cfg)
    return cid


def ensure_archive(dc: Discord, cfg: dict[str, Any], project: str, category: str) -> str:
    """카테고리의 #자료실(세션 없음, 봇이 결과물을 모아 올림). 지워졌으면 다시 만든다."""
    return _ensure_archive_in(dc, cfg, cfg["projects"][project], category)


def ensure_codex_archive(dc: Discord, cfg: dict[str, Any], category: str) -> str:
    """코덱스 카테고리(chat-bot)의 #자료실 — 설정 codex.archiveChannelId. 규칙은 ensure_archive 와 같다."""
    import marina_codex
    cc = marina_codex.codex_cfg(cfg)
    cfg["codex"] = cc
    return _ensure_archive_in(dc, cfg, cc, category)


FORUM_CHANNEL = "📋{}-작업"          # 프로젝트 이름을 붙인다 — 다 같은 이름이면 하나로 합친 것처럼 보였다(형 2026-10-30)


FORUM_TOPIC = "지시 하나에 글 하나 — 마리나가 만들고 태그를 바꾸고 닫아. 여기선 지시하지 않아(지시는 방 채널에)"


FORUM_TAGS = ("진행중", "답 필요", "완료", "끊김")


FORUM_POSTS = "forum-posts.json"        # 글 id → {ref, mid, channelId} (최근 500) — 글이 어느 방의 어느 지시인지


FORUM_POSTS_MAX = 500


def ensure_forum(dc: Discord, cfg: dict[str, Any], rec: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """방이 속한 카테고리의 📋작업 포럼(코덱스 방은 chat-bot 의 것) — (포럼 id, 태그 이름 → id). 자료실처럼 저장된 id 가
    Discord 에 있으면 그대로, 없으면 만들어 discord.json(forumChannelId·forumTags)에 적는다. 못 만들면 SessionError 가 그대로 올라간다."""
    import marina_room_store as mst
    import marina_session as ms
    if rec.get("kind") in mru.CHAT_KINDS:      # 채팅방·비서방(제한 세션)은 옛 진행 스레드 — 남의 글이 들어갈 길을 만들지 않는다
        raise mst.SessionError("채팅방은 포럼을 쓰지 않아")
    eng = marina_engine.hub_engine(rec)
    holder = eng.config_holder(cfg, rec)
    category = str(holder.get("categoryId") or "")
    if not category:
        raise mst.SessionError("포럼을 둘 카테고리가 아직 없어")
    guild = str(cfg["guildId"])
    cid = str(holder.get("forumChannelId") or "")
    found = next((c for c in dc.list_channels(guild) if cid and str(c.get("id")) == cid and c.get("type") == 15), None)
    if found is None:
        found = dc.create_forum(guild, FORUM_CHANNEL.format(eng.NAME if eng.HAS_OWN_HUB else rec.get("project") or ""),
                                category, FORUM_TOPIC, FORUM_TAGS)
        holder["forumChannelId"] = str(found["id"])
    tags = {str(t["name"]): str(t["id"]) for t in found.get("available_tags") or [] if t.get("name") and t.get("id")}
    if holder.get("forumChannelId") != cid or holder.get("forumTags") != tags:
        holder["forumTags"] = tags
        mst.save_config(cfg)
    return str(holder["forumChannelId"]), tags


def find_text_channel(dc: Discord, guild: str, parent: str, name: str) -> str | None:
    for c in dc.list_channels(guild):
        if c.get("type") == 0 and str(c.get("parent_id") or "") == str(parent) \
                and str(c.get("name") or "").lower() == name:
            return str(c["id"])
    return None


def channel_ids(dc: Discord, guild: str) -> set[str]:
    return {str(c.get("id")) for c in dc.list_channels(guild)}


_DISCORD_LINK = re.compile(r"^https?://(?:\w+\.)?discord(?:app)?\.com/channels/(\d+|@me)/(\d+)(?:/(\d+))?/?$")


def read_channel_text(target: str, limit: int = 20) -> str:
    """채널 ID 나 채널·메시지 링크의 글을 '시각 이름: 내용' 줄로(오래된 것부터). 메시지 링크면 그 글 포함 이전 limit 개."""
    import marina_room_store as mst
    import marina_session as ms
    target = target.strip()
    m = _DISCORD_LINK.match(target)
    if m:
        cid, mid = m.group(2), m.group(3)
    elif target.isdigit():
        cid, mid = target, None
    else:
        raise mst.SessionError(f"Discord 채널·메시지 링크나 채널 ID 가 아니야: {target}")
    limit = max(1, min(int(limit), 100))
    q = f"limit={limit}" + (f"&before={int(mid) + 1}" if mid else "")
    rows = Discord(mst.read_token(ms.load_config()))._req("GET", f"/channels/{cid}/messages?{q}") or []
    rows = sorted((r for r in rows if isinstance(r, dict) and str(r.get("id") or "").isdigit()), key=lambda r: int(r["id"]))
    kst = datetime.timezone(datetime.timedelta(hours=9))
    out = []
    for r in rows:
        try:
            ts = datetime.datetime.fromisoformat(str(r.get("timestamp") or "")).astimezone(kst).strftime("%m-%d %H:%M")
        except ValueError:
            ts = "?"
        a = r.get("author") or {}
        who = a.get("global_name") or a.get("username") or "?"
        body = str(r.get("content") or "")
        for e in r.get("embeds") or []:
            body += "\n" + " ".join(str(e.get(k) or "") for k in ("title", "description") if e.get(k))
        files = [str(x.get("filename") or "") for x in r.get("attachments") or []]
        if files:
            body += "\n[첨부] " + ", ".join(files)
        out.append(f"[{ts}] {who}: {body.strip()}")
    return "\n".join(out) if out else "(글 없음)"


def cli_read(a: Any) -> None:       # marina session read — marina_session.main 이 부른다
    print(read_channel_text(a.target, a.n))
