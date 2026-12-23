"""방 도구 — 첨부 받기·로비·채팅 도구·스레드·미리보기·공유 대기"""
from __future__ import annotations

from typing import Any
from pathlib import Path
import marina_discord_rest as mdr
import marina_reminders as mrm
import contextlib
import json
import os
import re
import time
import unicodedata
import uuid
import marina_room_rules as mru
import marina_room_store as mst
import marina_room_threads as mth
import marina_room_launch as mla


_CHAT_CONFIG_NAMES = (".mcp.json", "claude.md", "claude.local.md")


def chat_env(sdir: Path) -> dict[str, str]:
    import marina_session as ms
    return dict(mla.session_env(sdir, chat=True), ENABLE_CLAUDEAI_MCP_SERVERS="false")   # 형의 claude.ai 커넥터 끔


TAKE_MAX_FILE = 50 * 1024 * 1024          # 첨부 한 개 — 열어보기 서버 상한(marina_view.MAX_BYTES)과 같다(넘으면 페이지에 못 싣는다, 테스트가 강제)


TAKE_MAX_ROOM = 500 * 1024 * 1024         # 방 하나의 assets 합계


_TAKE_NAME_BAD = re.compile(r"[^A-Za-z0-9._\-\u3131-\u318e\uac00-\ud7a3]")


_TAKE_EXTS = frozenset("png jpg jpeg gif webp heic heif bmp tif tiff svg pdf txt md html htm csv json mp4 mov mp3 wav m4a "
                       "doc docx xls xlsx ppt pptx zip".split())      # name 에 준 꼬리가 이 확장자일 때만 버린다(v1.2 의 .2 는 이름의 일부)


_TAKE_RESERVED = _CHAT_CONFIG_NAMES + ("settings.json", "settings.local.json")


def _take_name(want: str, original: str) -> tuple[str, str]:
    """저장 이름 (줄기, 확장자). NFC → 허용 문자 외엔 '_', 확장자는 늘 원본 것.
    최종 이름(줄기+확장자)이 열어보기가 막는 이름(.env·id_ …)이거나 설정 파일 이름(CLAUDE.md·settings.json …)이면 앞에 '_'."""
    ext = re.sub(r"[^A-Za-z0-9]", "", Path(original).suffix)[:8].lower()
    base = unicodedata.normalize("NFC", want.strip() or Path(original).stem)
    if want.strip():
        m = re.search(r"(?<=.)\.([A-Za-z0-9]{1,5})$", base)
        if m and m.group(1).lower() in _TAKE_EXTS:
            base = base[:m.start()]
    stem = _TAKE_NAME_BAD.sub("_", base).lstrip(".")[:80] or "file"
    ext = "." + ext if ext else ""
    import marina_view
    if marina_view.blocked_name(Path(stem + ext)) or (stem + ext).casefold() in _TAKE_RESERVED:
        stem = "_" + stem
    return stem, ext


def _copy_limited(src: Any, dst: Any, size: int) -> None:
    """size 바이트까지만 복사한다 — 재는 사이 원본이 커져도 그만큼만."""
    left = size
    while left > 0:
        chunk = src.read(min(1 << 20, left))
        if not chunk:
            break
        dst.write(chunk)
        left -= len(chunk)


def _take_attachment(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """수신함(<상태 폴더>/inbox)의 일반 파일을 작업 폴더 rooms/<방 channelId>/assets/ 로 복사한다. 채팅방은 Bash 가 없어 직접 못 옮긴다.
    원본은 자기 방 수신함 안만(심볼릭 링크·.. 거절), 대상은 그 방 폴더만(방끼리·공개 링크로 안 섞이게). 돌려주는 것은 방 폴더·작업 폴더 기준 경로."""
    import marina_session as ms
    if rec.get("kind") != "chat" or not rec.get("root"):
        raise mst.SessionError("take_attachment 는 채팅방 전용이야")
    raw = str(args.get("path") or "").strip()
    if not raw or "\x00" in raw:
        raise mst.SessionError("path 가 필요해(수신함 파일의 경로나 이름)")
    if ".." in Path(raw).parts:
        raise mst.SessionError("'..' 이 든 경로는 쓸 수 없어")
    inbox = os.path.realpath(str(Path(str(rec["stateDir"])) / "inbox"))
    lex = raw if os.path.isabs(raw) else os.path.join(inbox, raw)
    lex = os.path.normpath(lex)
    for base in (inbox, os.path.join(str(rec["stateDir"]), "inbox")):
        if lex.startswith(base + os.sep):
            rel = os.path.relpath(lex, base)
            break
    else:
        raise mst.SessionError(f"이 방의 수신함 파일만 가져올 수 있어: {raw}")
    cur = inbox
    for part in Path(rel).parts:            # 중간 폴더·파일이 링크면 거절
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            raise mst.SessionError(f"링크는 가져올 수 없어: {raw}")
    if not os.path.isfile(cur):
        raise mst.SessionError(f"수신함에 그런 파일이 없어: {raw}")
    root = Path(os.path.realpath(str(rec["root"])))
    room = str(rec.get("channelId") or "")
    if not re.fullmatch(r"\d{1,25}", room):
        raise mst.SessionError("이 방의 기록에 채널 id 가 없어")
    dest_dir = root / "rooms" / room / "assets"
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise mst.SessionError("이 방의 첨부 폴더를 만들 수 없어 — 이 컴퓨터 주인에게 알려라")
    if os.path.realpath(str(dest_dir)) != str(dest_dir):          # 링크로 다른 곳을 가리키면 거절
        raise mst.SessionError("이 방의 첨부 폴더가 이상해 — 이 컴퓨터 주인에게 알려라")
    try:
        src_fd = os.open(cur, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise mst.SessionError(f"파일을 열 수 없어: {raw}")
    tmp = dest_dir / f".take-{uuid.uuid4().hex}.tmp"
    try:
        size = os.fstat(src_fd).st_size
        if size > TAKE_MAX_FILE:
            raise mst.SessionError(f"파일이 너무 커서({size // 1048576}MB) 가져올 수 없어 — {TAKE_MAX_FILE // 1048576}MB 까지만 돼")
        used = sum(p.stat().st_size for p in dest_dir.rglob("*") if p.is_file())
        if used + size > ms.TAKE_MAX_ROOM:
            raise mst.SessionError("더 못 가져온다 — 이 방에서 받은 사진이 500MB 를 넘었다. 이 컴퓨터 주인에게 정리를 부탁하라고 알려라")
        stem, ext = _take_name(str(args.get("name") or ""), os.path.basename(cur))
        try:
            with os.fdopen(os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out, \
                    os.fdopen(src_fd, "rb", closefd=False) as src:
                ms._copy_limited(src, out, size)
            n = 1
            while True:                                      # 같은 이름이 있으면 -2, -3 (link 는 덮어쓰지 않는다)
                fname = f"{stem}{ext}" if n == 1 else f"{stem}-{n}{ext}"
                try:
                    os.link(str(tmp), str(dest_dir / fname))
                    break
                except FileExistsError:
                    n += 1
        except OSError:
            raise mst.SessionError("파일을 가져오지 못했어 — 잠시 뒤 다시 해 보고, 계속 안 되면 이 컴퓨터 주인에게 알려라")
    finally:
        os.close(src_fd)
        with contextlib.suppress(OSError):
            tmp.unlink()
    kb = f"{size / 1048576:.1f}MB" if size >= 1048576 else f"{max(size // 1024, 1)}KB"
    return (f"가져왔어: rooms/{room}/assets/{fname} ({kb})\n"
            f"- 방 폴더 기준: assets/{fname}\n- 작업 폴더 기준: rooms/{room}/assets/{fname}\n"
            f"이 사진을 쓰는 HTML 은 `rooms/{room}/` 폴더 안에 만들어라(예: rooms/{room}/page.html 에서 src=\"assets/{fname}\") — "
            "다른 곳에 두면 미리보기·열어보기 링크에 사진이 안 실린다.")


def _shared_target(args: dict[str, Any]) -> tuple[dict[str, Any], Path, Path, "tuple[str, ...]"]:
    """공유·내보내기가 다룰 파일을 고른다 — (세션, 파일, 렌더 서버가 내줄 뿌리, 막을 폴더).
    방 폴더 밖·설정 파일·다른 방 자료는 여기서 거른다."""
    import marina_guards as mgd
    import marina_session as ms
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    rec = next((s for s in ms.load_sessions() if sdir and s.get("stateDir") == sdir), None)
    if not rec:
        raise mst.SessionError("이 세션의 기록을 찾지 못했어")
    import marina_local_model as mlm
    root = Path(os.path.realpath(str(mlm.files_dir(rec) if mlm.active(rec) else rec["root"])))     # 로컬 모델 방은 올린 파일만
    raw = str(args.get("path") or "")
    if not raw:
        raise mst.SessionError("path 가 필요해")
    path = Path(os.path.realpath(raw if os.path.isabs(raw) else str(root / raw)))
    if not str(path).startswith(str(root) + os.sep) or not path.is_file():
        raise mst.SessionError(f"이 폴더 안 파일만 공유할 수 있어: {raw}")
    parts_cf = [x.casefold() for x in path.relative_to(root).parts]
    if ".claude" in parts_cf or parts_cf[-1] in _CHAT_CONFIG_NAMES:
        raise mst.SessionError(f"설정 파일은 공유할 수 없어: {raw}")
    serve_root, block = root, ()
    if rec.get("kind") in mru.CHAT_KINDS:
        room = str(rec.get("channelId") or "")
        if mgd._room_violation(mgd._rooms_segments(root, str(path)), room, False):
            raise mst.SessionError("다른 방 폴더의 파일은 공유할 수 없어 — 이 방 폴더(rooms/<이 방 id>/) 안 파일만")
        mine = Path(os.path.realpath(str(root / "rooms" / room))) if room else None
        if mine is not None and str(path).startswith(str(mine) + os.sep):
            serve_root = mine                    # 방 폴더 안 페이지는 그 방 폴더만 내주는 렌더 서버로(다른 방 자료를 싣지 못하게)
        else:
            block = ("rooms",)                   # 맨 위 페이지는 rooms/ 를 못 싣는다
    return rec, path, serve_root, block


def _room_outdir(rec: dict[str, Any], name: str) -> Path:
    """내보낸 것도 그 방 폴더 안에 둔다(rooms/<방 id>/<name>) — 맨 위에 쌓으면 다른 방이 읽고,
    같은 이름 페이지끼리 덮어쓴다(리뷰 I1). 받은 첨부(take_attachment)와 같은 울타리."""
    import marina_session as ms
    if rec.get("kind") != "chat" or not rec.get("root"):
        raise mst.SessionError("이 도구는 채팅방 전용이야")
    room = str(rec.get("channelId") or "")
    if not re.fullmatch(r"\d{1,25}", room):        # isdigit() 은 '²' 도 참 — 형제 코드(take_attachment)와 같은 잣대로
        raise mst.SessionError("이 방의 채널을 찾지 못했어")
    return Path(os.path.realpath(str(rec["root"]))) / "rooms" / room / name


def _make_pdf(args: dict[str, Any]) -> str:
    """make_pdf — 인쇄용. 리플렛·제안서는 그림이 아니라 PDF 로 넘긴다(만드는법/리플렛.md)."""
    import marina_session as ms
    import marina_share
    rec, path, serve_root, block = _shared_target(args)
    if path.suffix.lower() not in (".html", ".htm"):
        raise mst.SessionError("HTML 만 PDF 로 뽑을 수 있어")
    out, why = marina_share.export_pdf(path, serve_root, _room_outdir(rec, "인쇄본"), block=block)
    if not out:
        raise mst.SessionError(f"PDF 를 뽑지 못했어: {why}")
    return f"인쇄용 PDF 야 — reply 의 files 로 첨부해:\n{out}"


def _make_image(args: dict[str, Any]) -> str:
    """make_image — HTML 을 쇼핑몰에 그대로 올릴 제 크기 PNG 로. 미리보기(폰 폭)와 쓰임이 다르다."""
    import marina_session as ms
    import marina_share
    rec, path, serve_root, block = _shared_target(args)
    if path.suffix.lower() not in (".html", ".htm"):
        raise mst.SessionError("HTML 만 이미지로 뽑을 수 있어")
    def num(key: str, default: int, lo: int, hi: int) -> int:
        got = args.get(key)
        try:
            v = default if got is None or got == "" else int(got)      # 0 은 기본값이 아니라 범위 오류다(리뷰 S5)
        except (TypeError, ValueError):
            raise mst.SessionError(f"{key} 는 숫자여야 해")
        if not lo <= v <= hi:
            raise mst.SessionError(f"{key} 는 {lo}~{hi} 사이여야 해")
        return v
    width = num("width", marina_share.UPLOAD_WIDTH, 320, 2000)
    slice_h = num("slice", marina_share.UPLOAD_SLICE, 600, 8000)
    files, why = marina_share.export_html(path, serve_root, _room_outdir(rec, "이미지"),
                                          width=width, slice_h=slice_h, block=block)
    if not files:
        raise mst.SessionError(f"이미지를 뽑지 못했어: {why}")
    return (f"올릴 수 있는 {width}px 이미지야 — reply 의 files 로 첨부해:\n" + "\n".join(str(f) for f in files)
            + (f"\n{why}" if why else ""))


_OPEN_CHAT_SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string", "description": "채널 이름: 영문 소문자·숫자·하이픈 (예: wedding-prep)"},
                   "title": {"type": "string", "description": "한글 제목 (예: 웨딩 준비)"}},
    "required": ["name", "title"]}


_LOBBY_TOOLS = [
    {"name": "open_chat", "description": "CHAT 카테고리에 새 대화방(채널+세션)을 연다. 방 링크를 돌려준다.",
     "inputSchema": _OPEN_CHAT_SCHEMA},
    {"name": "list_chats", "description": "지금 있는 대화방 목록(이름·제목·링크).",
     "inputSchema": {"type": "object", "properties": {}}}]


_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")


def lobby_tool(name: str, args: dict[str, Any]) -> str:
    """로비 MCP 도구 실행. 실패는 SessionError(사용자에게 그대로 보일 문장)."""
    import marina_room_new as mrw
    import marina_session as ms
    cfg = ms.load_config()
    link = "https://discord.com/channels/" + str(cfg["guildId"]) + "/{}"
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    me = next((s for s in ms.load_sessions() if sdir and s.get("stateDir") == sdir), None)
    project = str((me or {}).get("project") or mdr.CHAT_PROJECT)
    dev = not mth.is_chat_project(project)
    if name == "list_chats":
        rows = [f"- {s.get('title') or s['task']} ({s['task']}): {link.format(s.get('channelId'))}"
                for s in ms.load_sessions() if s.get("project") == project and s.get("kind") not in mru.LOBBY_KINDS]
        return "\n".join(rows) or ("아직 작업 채널이 없어" if dev else "아직 대화방이 없어")
    if name == "open_chat":
        slug, title = str(args.get("name") or ""), str(args.get("title") or "").strip()
        if not _SLUG.fullmatch(slug):
            raise mst.SessionError("방 이름은 영문 소문자·숫자·하이픈만 (예: wedding-prep)")
        if not title or len(title) > 80:
            raise mst.SessionError("제목이 필요해(80자 이내)")
        if re.search(r"[@<>\n\r`]", title):
            raise mst.SessionError("제목에 @ < > ` 줄바꿈은 쓸 수 없어")
        if dev:
            # 서비스 자동 실행은 수 분 걸려 도구 호출이 끊긴다 — 세션 안에서 marina start
            r = ms.cmd_new(project, slug, start=False, title=title)
            try:
                ms.Discord(mst.read_token(cfg)).send_message(str(r["channelId"]),
                    f"🛠 **'{title}' 작업 채널이야.** 워크트리: `{r['root']}`\n"
                    "• 여기서 지시하면 돼. 서비스가 필요하면 'marina start 해줘' 라고 해.")
            except mst.SessionError:
                pass
            return f"열었어: {title} → {r['url']}"
        r = mrw.cmd_new_chat(slug, title=title, project=project)
        return f"열었어: {title} → {r['url']}" + (f"\n(참고: {r['warning']})" if r.get("warning") else "")
    raise mst.SessionError(f"없는 도구: {name}")


_CHAT_TOOLS_MCP = [
    {"name": "share_file",
     "description": "만든 결과물을 Discord 로 보낼 준비를 한다. 열어보기 주소를 만들고(주소를 못 만들 때만 HTML·md 미리보기 사진), #자료실 에도 모아 올린다. "
                    "결과물을 만들면 **시키지 않아도** 하나씩 이걸로 넘기고, 돌려받은 파일을 **전부** reply 의 files 로 "
                    "첨부하고 열어보기 주소를 reply 본문에 넣어라 — 파일 이름만 적어 주는 것은 안 보낸 것이다"
                    "(상대는 이 컴퓨터의 폴더를 볼 수 없다).",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string", "description": "이 폴더 안 파일 경로(상대·절대)"},
                                    "title": {"type": "string", "description": "결과물 제목(자료실 표시용)"}},
                     "required": ["path"]}},
    {"name": "make_image",
     "description": "다 만든 HTML 을 올릴 수 있는 제 크기 PNG 로 뽑는다(쇼핑몰 상세페이지·리플렛). 미리보기(폰 폭 확인용)와 달리 그대로 올리는 그림이다. "
                    "길면 섹션 경계에서 여러 장으로 나눠 준다. 돌려받은 파일들을 reply 의 files 로 첨부해라.",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string", "description": "이 방 폴더 안 HTML 경로"},
                                    "width": {"type": "integer", "description": "가로 픽셀(기본 860 — 네이버 스마트스토어. 쿠팡은 780)"},
                                    "slice": {"type": "integer", "description": "한 장의 최대 세로 픽셀(기본 3000)"}},
                     "required": ["path"]}},
    {"name": "make_pdf",
     "description": "다 만든 HTML 을 인쇄용 PDF 로 뽑는다(리플렛·제안서). 페이지에 쓴 @page 규격(A4·재단 여백)을 그대로 지킨다. "
                    "돌려받은 파일을 reply 의 files 로 첨부해라.",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string", "description": "이 방 폴더 안 HTML 경로"}},
                     "required": ["path"]}},
    {"name": "take_attachment",
     "description": "Discord 로 받은 첨부(수신함)를 이 방 폴더(rooms/<방 id>/assets/)로 가져온다. HTML·문서에 넣을 사진은 먼저 이걸로 가져와라. "
                    "돌려받은 경로 안내대로 HTML 은 rooms/<방 id>/ 안에 만들고 src 는 assets/파일 로 쓴다.",
     "inputSchema": {"type": "object",
                     "properties": {"path": {"type": "string", "description": "수신함 파일의 경로나 파일 이름(download_attachment 가 알려 준 것)"},
                                    "name": {"type": "string", "description": "저장할 파일 이름(선택, 확장자는 원본 것을 쓴다)"}},
                     "required": ["path"]}},
    {"name": "ask_terminal",
     "description": "직접 돌려 봤는데 사람 입력(금고 잠금 해제, 로그인의 비번·2FA, 래퍼의 확인 입력)에 막힌 명령만 Discord 에 [터미널에서 열기] 버튼으로 넘긴다. "
                    "상대가 누르면 이 워크트리 폴더의 터미널에 명령이 입력만 돼 있고 Enter 는 상대가 친다. 개발 세션 전용. 한 줄 명령만.",
     "inputSchema": {"type": "object",
                     "properties": {"command": {"type": "string", "description": "입력해 둘 명령(한 줄, 개행 불가)"},
                                    "why": {"type": "string", "description": "왜 필요한지 한 줄(Discord 메시지에 표시)"}},
                     "required": ["command"]}},
    {"name": "remind_at",
     "description": "한 번만 울리는 알림을 예약한다 — 그 시각에 마리나가 이 방에 글을 넣어 주고, 그때 네가 상대에게 알린다. "
                    "\"내일 9시 30분에 ○○ 알려줘\" 같은 부탁에 쓴다. 매일 같은 시각(아침 브리핑)은 이걸로 하는 게 아니다. "
                    "시각은 네가 오늘 날짜를 보고 'YYYY-MM-DD HH:MM' 으로 바꿔서 준다. 달력 일정과는 별개다 — "
                    "일정에도 넣어야 하면 calendar_add 를 따로 쓴다.",
     "inputSchema": {"type": "object",
                     "properties": {"when": {"type": "string", "description": "알릴 시각 'YYYY-MM-DD HH:MM'(이 컴퓨터 시간)"},
                                    "text": {"type": "string", "description": "그때 알릴 내용(500자 이내). 네가 그 시각에 말할 문구다"}},
                     "required": ["when", "text"]}},
    {"name": "remind_list",
     "description": "이 방에 예약해 둔 알림 목록(시각·내용·번호).",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "remind_cancel",
     "description": "예약해 둔 알림을 지운다. 번호는 remind_list 로 확인한다.",
     "inputSchema": {"type": "object",
                     "properties": {"id": {"type": "string", "description": "예약 번호"}},
                     "required": ["id"]}},
    {"name": "open_thread",
     "description": "이 방에 이름 붙인 주제 스레드를 만든다(예: 'cellabo'). 한 주제를 길게 이어 갈 때 — 방이 섞이지 않는다. "
                    "돌려받은 스레드 ID 를 reply 의 chat_id 로 쓰면 그 스레드에 글이 간다. 스레드에서 상대가 하는 말도 이 방으로 들어온다. "
                    "중간 진행 보고(progress)와는 다른 것이다.",
     "inputSchema": {"type": "object",
                     "properties": {"name": {"type": "string", "description": "스레드 이름(90자 이내)"}},
                     "required": ["name"]}},
    {"name": "progress",
     "description": "아직 안 끝난 작업의 중간 보고를 지시 하나당 진행 글 하나에 남긴다(알림 없이). 같은 message_id 면 같은 글의 진행 메시지 하나를 고쳐 쓴다"
                    "(줄마다 새 메시지가 쌓이지 않고, 앞 줄 3개가 작게 남는다). 최종 결과는 진행 글이 아니라 채널에 reply 로 보낸다.",
     "inputSchema": {"type": "object",
                     "properties": {"message_id": {"type": "string", "description": "지시한 Discord 메시지 ID(<channel> 태그의 message_id)"},
                                    "text": {"type": "string", "description": "진행 한 줄"}},
                     "required": ["message_id", "text"]}}]


TOPIC_ARCHIVE_MINS = 10080      # 주제 스레드는 7일 열어 둔다(진행 스레드의 60분과 다르다 — 사람이 이어서 말하는 곳)


def _put_members(dc: "Discord", tid: str, uids: list[str], tried: list[str]) -> int:
    """스레드에 사람을 넣는다(넣은 수). 개별 실패는 넘어간다 — 역할이 없어 채널을 못 보는 사람 등."""
    import marina_session as ms
    n = 0
    for uid in uids:
        if uid in tried:
            continue
        tried.append(uid)
        try:
            dc._req("PUT", f"/channels/{tid}/thread-members/{uid}")
            n += 1
        except mst.SessionError:
            pass
    return n


def _join_thread(dc: "Discord", sd: Any, channel: str, tid: str, members: int = 0) -> str:
    """방 사람을 스레드에 넣고 안내 한 줄을 돌려준다. Discord 스레드는 **들어가 있는 사람의** 사이드바에만
    뜬다 — 넣어 주지 않으면 방 사람이 채널 옆 스레드 목록을 뒤져야 찾는다(형 2026-10-21: "왜 왼쪽 채널 밑에
    안 나와?"). `PUT …/thread-members/{uid}` 는 멱등이라 이미 있는 스레드에 다시 불러도 안전하다
    (리뷰 I-1: 그래서 '이미 있어' 경로도 이걸 부른다 — 안 그러면 먼저 만든 스레드는 복구할 길이 없다).
    `members` = 지금 스레드 멤버 수(아는 경우). 1(봇만)보다 많으면 **열어 달라고 한 사람만** 넣는다 —
    Leave Thread 를 누른 사람을 부를 때마다 다시 끌어오지 않게(리뷰 S-1)."""
    import marina_session as ms
    tried: list[str] = []
    asker = mth.asker_id(dc, sd, channel)
    joined = _put_members(dc, tid, [asker] if asker else [], tried)      # 열어 달라고 한 사람은 늘 1순위
    if members <= 1:
        # 허용 목록이 있으면 그게 명시적 명단이다 — 관측(최근 발화자)은 그게 없거나,
        # 낡아서 한 명도 못 넣었을 때만 쓴다(리뷰 S-3·S-6)
        joined += _put_members(dc, tid, mth.room_people(sd, channel), tried)
        if joined == 0:
            joined += _put_members(dc, tid, mth.recent_room_people(dc, channel), tried)
    if joined:
        return f"방 사람 {joined}명이 들어가 있어(사이드바에 보인다). "
    if members > 1:
        return "이미 사람이 들어가 있어. "
    if tried:
        return ("방 사람을 스레드에 넣지 못했어 — 사이드바엔 안 보일 수 있으니 "
                "채널 이름 옆 스레드 목록에서 열라고 알려 줘. ")
    return "사이드바엔 안 보일 수 있어 — 채널 이름 옆 스레드 목록에서 열라고 알려 줘. "


def _open_thread(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """이 방에 이름 붙인 주제 스레드를 만든다. 진행 스레드(_progress)와 달리 머리 메시지가 없고 접히지 않는다."""
    import marina_session as ms
    if rec.get("kind") not in mru.CHAT_KINDS:
        raise mst.SessionError("open_thread 는 대화방 전용이야")
    flat = re.sub(r"\s+", " ", str(args.get("name") or ""))      # 줄바꿈·탭은 공백으로(Cc 라서 먼저 지우면 단어가 붙는다)
    name = "".join(c for c in flat if unicodedata.category(c) not in ("Cc", "Cf")).strip()
    if not name:
        raise mst.SessionError("스레드 이름이 필요해")
    if len(name) > 90:
        raise mst.SessionError("스레드 이름은 90자까지야")
    if re.search(r"[<>@`]", name):                      # 줄바꿈은 위에서 이미 공백으로 바뀐다
        raise mst.SessionError("스레드 이름에 @ < > ` 는 쓸 수 없어")
    cfg = ms.load_config()
    sd = str(rec.get("stateDir") or "/nonexistent")
    link = f"https://discord.com/channels/{cfg['guildId']}/"
    dc = ms.Discord(ms.read_token_file(ms.token_file(cfg, str(rec.get("project") or ""))))   # 세션 자신이 부르는 도구 — 세션과 같은 봇
    same = [t for t, v in mth.room_threads(sd).items() if str(v.get("name") or "") == name]
    if same:      # 봇은 스레드를 지울 수 없다(Manage Threads 없음) — 같은 이름을 또 만들면 영구히 쌓인다
        try:      # 사람이 손으로 지웠을 수도 있다 — 그때만 장부에서 빼고 새로 만든다(리뷰 I-3·S7)
            info = dc._req("GET", f"/channels/{same[-1]}")
            # 먼저 만든 스레드도 멤버를 채운다. 이미 사람이 있으면(member_count > 1) 지시자만 — 리뷰 S-1
            note = _join_thread(dc, sd, str(rec["channelId"]), same[-1],
                                int((info or {}).get("member_count") or 0))
            return (f"'{name}' 스레드는 이미 있어 (id {same[-1]})\n{link}{same[-1]}\n"
                    + note + "reply 의 chat_id 를 이 id 로 보내면 돼.")
        except mst.DiscordError as exc:
            if exc.code != 404:
                raise
            mth.forget_room_threads(sd, same, keep_named=False)
    try:
        tid = str(dc._req("POST", f"/channels/{rec['channelId']}/threads",
                          {"name": name, "type": 11, "auto_archive_duration": TOPIC_ARCHIVE_MINS})["id"])
    except mst.DiscordError as exc:
        if exc.code == 403:
            raise mst.SessionError("스레드를 만들 권한이 없어 — 봇 역할에 '공개 스레드 만들기'가 필요해") from None
        raise
    mth.remember_room_thread(sd, tid, name)      # 훅·깨우기가 이 스레드 글을 이 방 지시로 보게(쓰기 실패는 안 터진다 —
                                             # 여기서 터지면 세션이 방금 만든 id 를 잃고 또 만든다, 리뷰 I-E)
    note = _join_thread(dc, sd, str(rec["channelId"]), tid)
    return (f"'{name}' 스레드를 열었어 (id {tid})\n{link}{tid}\n"
            "이 주제 글은 reply 의 chat_id 를 이 스레드 id 로 보내. 스레드에서 상대가 하는 말도 이 방 세션으로 들어온다. "
            + note + "한 번 만든 스레드는 지울 수 없으니 같은 주제면 이 id 를 계속 써라. "
            f"{TOPIC_ARCHIVE_MINS // 1440}일 동안 아무 말이 없으면 Discord 가 접는데, 그땐 방에 쓰거나 글을 보내면 다시 열린다.")


def _ask_terminal(rec: dict[str, Any], args: dict[str, Any]) -> str:
    """사람이 직접 실행할 명령을 [터미널에서 열기] 링크 버튼으로 채널에 보낸다. 대시보드·runtime 없이 discord 플러그인(marina_termbridge)이 혼자 한다."""
    import marina_session as ms
    if rec.get("kind") in mru.CHAT_KINDS:
        raise mst.SessionError("ask_terminal 은 개발 세션 전용이야")
    command, why = str(args.get("command") or ""), str(args.get("why") or "").strip()
    if not command.strip():
        raise mst.SessionError("command 가 필요해")
    import marina_termbridge as tb
    import marina_view as mv
    ask_human = "이 명령은 맥 앞에서 직접 실행해 달라고 형에게 reply 로 부탁해(명령 원문을 같이 적어)"
    cfg = ms.load_config()
    if mv.term_url(cfg, "x") is None:      # 공개 주소(view.publicBase)가 없으면 폰에서 열 링크를 못 만든다 — 터미널도 안 띄운다
        raise mst.SessionError(f"터미널 링크를 만들지 못했어(view.publicBase 가 설정돼 있지 않아) — {ask_human}")
    try:
        token = tb.create(str(rec["root"]), command, why, str(rec.get("channelId") or ""))   # 개행·제어 문자·1500자 초과는 여기서 거부
    except ValueError as exc:
        raise mst.SessionError(f"터미널을 만들지 못했어({str(exc)[:200]}) — {ask_human}")
    url = str(mv.term_url(cfg, token))
    # 보이는 명령 = 실제 명령: 자르지 않고, 명령 안의 백틱보다 긴 울타리로 감싼다
    fence = "`" * max(3, max((len(m) for m in re.findall(r"`+", command)), default=0) + 1)
    why = "".join(c for c in re.sub(r"\s+", " ", why) if unicodedata.category(c) not in ("Cc", "Cf"))   # 한 줄·보이지 않는 문자 제거
    esc_why = re.sub(r"([\\`*_~|>#\[\]()])", r"\\\1", why.replace("@", ""))[:300]   # 마크다운 링크·서식이 렌더되지 않게
    head = ("🖥 " + esc_why + "\n") if why else "🖥 터미널에서 직접 실행해 줘\n"
    import marina_journal as mj
    room = str(rec.get("channelId") or "")
    noted = mj.record(room, "terminal", key=f"term:{token}", text=f"{head}{fence}\n{command}\n{fence}\n터미널에서 열기: {url}",
                      sid=str(rec.get("sessionId") or ""), data={"url": url})          # 기록 먼저 — 꺼진 방은 None
    try:
        if not mj.claim(noted):
            raise mst.SessionError("앞 글이 밀려 있어 순서대로 올릴게")
        made = mj.quick(ms.Discord(mst.read_token(cfg)), room)._req("POST", f"/channels/{rec['channelId']}/messages", {
            **mj.stamp(noted), "content": f"{head}{fence}\n{command}\n{fence}", "allowed_mentions": {"parse": []},
            "components": [{"type": 1, "components": [{"type": 2, "style": 5, "label": "터미널에서 열기", "url": url}]}]})
        mj.sent(noted, str((made or {}).get("id") or ""))
    except Exception as exc:        # 버튼을 못 보내도 세션이 막히지 않게 — 같은 안내로(떠 있던 터미널은 치운다)
        if noted is not None:
            mj.retry(noted)
            return "디코에는 버튼을 못 보냈고 모도리에는 링크를 올렸어 — 명령이 끝나면 알림이 와. 결과는 형이 넘겨 줄 때까지 기다려."
        tb.revoke(token)
        raise mst.SessionError(f"터미널 버튼을 못 보냈어({str(exc)[:200]}) — {ask_human}")
    return "버튼 보냈어 — 명령이 끝나면 알림이 와. 결과는 형이 넘겨 줄 때까지 기다려."


PREVIEW_KEEP_S = 3600.0


def prune_previews(max_age: float = PREVIEW_KEEP_S) -> int:
    """개발 방 미리보기 그림은 디스코드 첨부로 올라가면(사본이 디스코드에) 다 쓴 중간 파일 — 1시간 지난 것은 지운다.
    정리 없이 1001장·511MB 가 쌓였다(형 2026-11-09 "파일로 던지고 지우면"). 새 미리보기를 만들 때마다 전체를 한 번 훑는다."""
    import marina_session as ms
    base = mst.marina_home() / "share-previews"
    cut, n = time.time() - max_age, 0
    try:
        dirs = list(base.iterdir())
    except OSError:
        return 0
    for d in dirs:
        try:
            for f in d.iterdir():
                if f.is_file() and f.stat().st_mtime < cut:
                    f.unlink()
                    n += 1
        except OSError:
            continue
    return n


def _dev_preview_dir(rec: dict[str, Any]) -> Path:
    """개발 세션 미리보기 폴더 — 워크트리 밖(git add 로 딸려 가지 않게) + 상태 폴더 밖(공식 Discord 플러그인이 자기 상태 폴더 안
    파일 첨부를 'refusing to send channel state' 로 거부한다, 2026-10-05 실측)."""
    import marina_session as ms
    return mst.marina_home() / "share-previews" / f"{rec.get('project')}-{rec.get('task')}"


def chat_tool(name: str, args: dict[str, Any]) -> str:
    """채팅·개발 세션 MCP 도구. 실패는 SessionError."""
    import marina_hooks_activity as mha
    import marina_guards as mgd
    import marina_journal as mj
    import marina_session as ms
    import marina_engine
    sdir = os.environ.get("DISCORD_STATE_DIR") or ""
    rec = next((s for s in ms.load_sessions() if sdir and s.get("stateDir") == sdir), None)
    if name == "media_pipeline":
        import marina_media_pipeline as mmp
        return mmp.call(rec, args)    # 호출 때 실제 상태 폴더로 기록·호스트 설정을 다시 확인한다
    eng = marina_engine.engine_of(rec)
    if name in {t["name"] for t in eng.DISCORD_TOOLS}:      # 공식 플러그인이 없는 엔진(코덱스)만 이 서버가 답·반응 도구를 받는다
        return eng.discord_tool(rec, name, args)
    if name == "reply" and rec and mj.enabled(str(rec.get("channelId") or "")):   # 켜진 클로드 방 — 닫기·완료 표시는 PostToolUse 훅
        import marina_discord_tools as dt
        token = ms.read_token_file(ms.token_file(ms.load_config(), str(rec.get("project") or "")))
        return dt._reply(rec, ms.Discord(token), token, args, close=False)
    if name == "ask_terminal":
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in ms.load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec or not rec.get("channelId"):
            raise mst.SessionError("이 세션의 기록을 찾지 못했어")
        return _ask_terminal(rec, args)
    if name == "take_attachment":
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in ms.load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec:
            raise mst.SessionError("이 세션의 기록을 찾지 못했어")
        return _take_attachment(rec, args)
    if name in ("remind_at", "remind_list", "remind_cancel"):
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in ms.load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec or not rec.get("channelId"):
            raise mst.SessionError("이 세션의 기록을 찾지 못했어")
        if rec.get("kind") != "chat":
            raise mst.SessionError("알림 예약은 대화방 전용이야")
        return {"remind_at": mrm._remind_at, "remind_list": mrm._remind_list, "remind_cancel": mrm._remind_cancel}[name](rec, args)
    if name == "open_thread":
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in ms.load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec or not rec.get("channelId"):
            raise mst.SessionError("이 세션의 기록을 찾지 못했어")
        return _open_thread(rec, args)
    if name == "progress":
        sdir = os.environ.get("DISCORD_STATE_DIR") or ""
        rec = next((s for s in ms.load_sessions() if sdir and s.get("stateDir") == sdir), None)
        if not rec or not rec.get("channelId"):
            raise mst.SessionError("이 세션의 기록을 찾지 못했어")
        return ms._progress(rec, args)
    if name in ("make_image", "make_pdf"):
        return _make_image(args) if name == "make_image" else _make_pdf(args)
    if name != "share_file":
        raise mst.SessionError(f"없는 도구: {name}")
    import marina_share
    rec, path, serve_root, block = _shared_target(args)
    root = Path(os.path.realpath(str(rec["root"])))
    files, notes = [path], []
    if rec.get("kind") not in mru.CHAT_KINDS:
        prune_previews()
    cfg = ms.load_config()
    view_url = ""
    if path.suffix.lower() in mgd._VIEW_SUFFIXES:
        # 폰·다른 사람이 여는 보기 주소 — discord 가 혼자 한다(링크가 열쇠, 기한 없음). 개발·채팅 세션 둘 다
        import marina_view
        if not marina_view.public_url(cfg, "x"):
            notes.append("(열어보기 주소는 아직 설정 전이라 생략 — 첨부만 보내. 설정은 형이 `marina-session view-setup`)")
        else:
            try:
                url = marina_view.public_url(cfg, marina_view.create(str(root), str(path), str(rec.get("channelId") or "")))
                view_url = url
                notes.append(f"열어보기: {url} — reply 본문에 이 주소를 넣어")
            except (ValueError, OSError) as exc:
                notes.append(f"열어보기 링크를 만들지 못했어({exc}) — 첨부만 보내")
    if not view_url:
        # 미리보기 사진은 열어보기 주소가 없을 때만 — 주소가 있으면 폰에서 바로 열린다(형 2026-12-06 "전부 다 찍지 말자", 크롬 렌더 아낌)
        if path.suffix.lower() in (".html", ".htm"):
            # 개발 세션은 레포 밖(상태 폴더)에 — 워크트리에 두면 git add 로 커밋에 딸려 간다(리뷰)
            # 채팅방 미리보기는 아직 방 폴더 밖(맨 위)이라 다른 방이 읽을 수 있다 — make_image·make_pdf 는 rooms/<방>/ 안으로 옮겼다(별건)
            outdir = root / "미리보기" if rec.get("kind") in mru.CHAT_KINDS else _dev_preview_dir(rec)
            prev, why = marina_share.render_html(path, serve_root, outdir, block=block)
            if not prev:
                notes.append(f"미리보기를 만들지 못했어({why}) — HTML 파일만 보내")
            else:
                files = [marina_share.compact_image(prev)] + files     # 보기용이라 WebP·JPEG 로 줄여 보낸다(4MB PNG)
                if why:
                    notes.append(why)
        if path.suffix.lower() in (".md", ".markdown"):
            outdir = root / "미리보기" if rec.get("kind") in mru.CHAT_KINDS else _dev_preview_dir(rec)
            imgs, why = marina_share.render_md(path, serve_root, outdir, block=block)
            if not imgs:
                notes.append(f"미리보기를 만들지 못했어({why}) — md 파일만 보내")
            else:
                files = [marina_share.compact_image(i) for i in imgs] + files
                if why:
                    notes.append(why)
    title = str(args.get("title") or path.stem).replace("@", "").replace("\n", " ")[:80]
    try:
        arch = str(marina_engine.hub_engine(rec).config_holder(cfg, rec).get("archiveChannelId") or "")
    except mst.SessionError:      # 프로젝트 설정이 없는 방 — 자료실 없이 간다
        arch = ""
    if arch:
        room = str(rec.get("title") or rec.get("task")).replace("@", "")
        big = [f for f in files if f.stat().st_size > 10 * 1024 * 1024]
        # 원래 대화로 바로 가는 링크 — 지금 답하고 있는 지시 메시지(답은 그 바로 아래에 달린다). 형 2026-10-06
        mid = str(mha._activity_state(Path(str(rec.get("stateDir") or "/nonexistent"))).get("mid") or "")
        och = str((mha._activity_state(Path(str(rec.get("stateDir") or "/nonexistent"))).get("chans") or {}).get(mid)
                  or rec.get("channelId") or "")      # 스레드 글이면 그 스레드 — 방 채널로 쓰면 죽은 링크가 된다
        origin = (f" · [원문 보기](<https://discord.com/channels/{cfg['guildId']}/{och}/{mid}>)"
                  if re.fullmatch(r"\d{5,25}", mid) else "")
        try:
            marina_share.upload_message(ms.Discord(mst.read_token(cfg)).base, mst.read_token(cfg), arch,
                                        f"📎 [{room}] {title}\n원래 방: <#{rec.get('channelId')}>{origin}" + (f"\n열어보기: <{view_url}>" if view_url else ""),
                                        [f for f in files if f not in big])
            notes.append("#자료실 에도 올렸어")
        except Exception as exc:
            notes.append(f"#자료실 올리기 실패: {exc}")
    if rec.get("kind") not in mru.CHAT_KINDS and marina_engine.engine_of(rec).HAS_CHANNEL_PLUGIN:
        _remember_share(Path(str(rec.get("stateDir") or "/nonexistent")), files)
    return "reply 의 files 로 첨부할 파일:\n" + "\n".join(str(f) for f in files) + \
        ("\n" + "\n".join(notes) if notes else "")


_SHARE_PENDING = "share-pending.json"


_REPLY_MAX_FILES = 10


_REPLY_MAX_BYTES = 25 * 1024 * 1024


_REPLY_AUTO_BYTES = 20 * 1024 * 1024    # 훅이 자동으로 붙이는 첨부의 합계 한도(직접 넣은 것 포함)


def _fsize(f: str) -> int:
    try:
        return os.path.getsize(f)
    except OSError:
        return 0


def _remember_share(sd: Path, files: list) -> None:
    """share_file 이 돌려준 첨부를 적어 둔다 — 다음 답장에 빠졌으면 훅이 붙인다(형 2026-11-09 "어디는 첨부 보이고 어디는 안 보이고":
    방 답의 첨부를 모델에 맡겨 13/284 건이 빈손으로 나갔다)."""
    import marina_hooks_activity as mha
    import marina_session as ms
    if not sd.is_dir():
        return
    try:
        old = json.loads((sd / _SHARE_PENDING).read_text(encoding="utf-8"))
        prev = [str(x) for x in old.get("files") or []] if time.time() - float(old.get("ts") or 0) < PREVIEW_KEEP_S else []
    except (OSError, ValueError, AttributeError, TypeError):
        prev = []
    merged = list(dict.fromkeys(prev + [str(f) for f in files]))
    try:
        mst._write_json(sd / _SHARE_PENDING, {"files": merged, "ts": time.time()})
    except OSError:
        pass


def _take_share_pending(sd: Path) -> list[str]:
    f = sd / _SHARE_PENDING
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        f.unlink()
    except (OSError, ValueError):
        return []
    if not isinstance(d, dict) or time.time() - float(d.get("ts") or 0) >= PREVIEW_KEEP_S:
        return []
    out = []
    for x in d.get("files") or []:
        try:
            if os.path.isfile(str(x)) and os.path.getsize(str(x)) <= _REPLY_MAX_BYTES:
                out.append(str(x))
        except OSError:
            continue
    return out
