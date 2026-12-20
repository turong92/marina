"""봇(bot.ts)이 부르는 명령줄 입구 — interrupt·perm·slash-cmd·say·type·new-from-text 등을 각 모듈로 나눈다 (marina_discord_bot 에서 뗌)"""
from __future__ import annotations

import json
import marina_discord_input
import marina_discord_panel
import marina_discord_slash
import marina_session as ms
import os
import sys


def main(argv: list[str]) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="marina_discord_bot")
    sub = p.add_subparsers(dest="cmd", required=True)
    it = sub.add_parser("interrupt")
    it.add_argument("--channel", required=True)
    it.add_argument("--user", required=True)
    it.add_argument("--message", required=True)
    pm = sub.add_parser("perm")
    pm.add_argument("--channel", required=True); pm.add_argument("--user", required=True)
    pm.add_argument("--token", required=True); pm.add_argument("--allow", action="store_true"); pm.add_argument("--pick", type=int, default=0)
    sc = sub.add_parser("slash-cmd")
    sc.add_argument("--channel", required=True); sc.add_argument("--user", required=True); sc.add_argument("--name", required=True)
    sc.add_argument("--value", default=""); sc.add_argument("--args", default=""); sc.add_argument("--message", default="")
    sk = sub.add_parser("skills")
    sk.add_argument("--channel", required=True); sk.add_argument("--query", default="")
    sub.add_parser("commands")
    sy = sub.add_parser("say")
    sy.add_argument("--channel", required=True); sy.add_argument("--user", required=True); sy.add_argument("--message", default="")
    sg = sub.add_parser("suggest")
    sg.add_argument("tmux"); sg.add_argument("channel"); sg.add_argument("msg"); sg.add_argument("started", type=float)
    ty = sub.add_parser("type")
    ty.add_argument("tmux"); ty.add_argument("text"); ty.add_argument("channel"); ty.add_argument("mid")
    ty.add_argument("button", nargs="?", default="")
    nt = sub.add_parser("new-from-text")
    nt.add_argument("--project", required=True); nt.add_argument("--user", required=True); nt.add_argument("--text", required=True)
    nt.add_argument("--channel", required=True); nt.add_argument("--name", default="형")
    vw = sub.add_parser("view")
    vw.add_argument("--channel", required=True)
    vw.add_argument("--user", required=True)
    sl = sub.add_parser("slash")
    sl.add_argument("tmux")
    sl.add_argument("command")
    sl.add_argument("channel")
    sl.add_argument("message")
    a = p.parse_args(argv)
    if a.cmd in ("interrupt", "perm", "slash-cmd", "skills", "say", "view"):
        a.channel = ms.room_channel(a.channel)        # 포럼 글 안에서 누른 것 — 봇은 글 id 를 넘기고 방은 장부가 안다
    if a.cmd == "perm":
        try:
            print(marina_discord_slash.perm(a.channel, a.user, a.token, a.allow, a.pick))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "slash-cmd":
        try:
            print(marina_discord_slash.slash(a.channel, a.user, a.name, a.value, a.args, a.message))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "skills":
        rec = next((s for s in ms.load_sessions() if str(s.get("channelId")) == str(a.channel)), None)
        print(json.dumps(marina_discord_slash.list_skills(rec, a.query) if rec and rec.get("kind") not in ms.CHAT_KINDS else [], ensure_ascii=False))
        return 0
    if a.cmd == "commands":
        print(json.dumps(marina_discord_slash.slash_commands(), ensure_ascii=False))
        return 0
    if a.cmd == "say":
        try:
            print(marina_discord_input.say(a.channel, a.user, a.message))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "suggest":
        marina_discord_input.run_suggest(a.tmux, a.channel, a.msg, started=a.started)
        return 0
    if a.cmd == "type":
        if marina_discord_input.typeable(a.text, a.channel):
            keep = ms.is_keep_prompt(a.text) or a.text == ms.CONTINUE_TEXT     # 이어서는 사람 글처럼 다루지만 입력은 같은 확인·기록 경로
            krec = next((x for x in ms.load_sessions() if str(x.get("channelId")) == str(a.channel)), None) if keep else None
            if keep:
                import marina_discord_idle as mi
            typed = marina_discord_slash.run_slash(a.tmux, a.text, a.channel, a.mid,
                              timeout=float(os.environ.get("MARINA_TYPE_TIMEOUT") or marina_discord_input.type_timeout(a.text)),
                              busy_after=marina_discord_input.room_send_busy_after(a.text),
                              return_after_type=keep,       # 캐시 손쓰기는 치기만 하고 끝을 기다리지 않는다(slash.lock 을 오래 쥐지 않게)
                              guard=(lambda: bool(krec) and mi.keep_guard(krec, a.text)) if keep else None)
            if keep and typed and krec:
                mi.keep_done(krec)                          # 친 것까지가 성공 — 그제야 기준 시각을 적는다
            import marina_discord_wake as mw
            if not typed and a.text.startswith(mw.ROOM_SEND_PREFIX):        # room-send 글이 끝내 안 들어갔다 — 조용히 사라지지 않게 대상 채널에 알린다
                marina_discord_input._room_send_lost(a.channel, a.text)
            if not typed and a.button:
                marina_discord_input._restore_suggest(a.channel, a.button, a.text[len(marina_discord_input.SUGGEST_MARK):] if a.text.startswith(marina_discord_input.SUGGEST_MARK) else a.text)
        return 0
    if a.cmd == "new-from-text":
        # 봇이 띄운 python 의 PATH 는 짧다(<bun>:/usr/bin:/bin) — claude·tmux·git 을 찾게 데몬과 같은 경로로 보강
        os.environ["PATH"] = ms.daemon_path() + ":" + os.environ.get("PATH", "")
        print(marina_discord_panel.new_from_text(a.project, a.user, a.text, a.channel, a.name))
        return 0
    if a.cmd == "view":
        try:
            print(marina_discord_input.view(a.channel, a.user))
        except ms.SessionError as exc:
            print(str(exc))
        return 0
    if a.cmd == "slash":
        if ms.slash_allowed(a.command):
            marina_discord_slash.run_slash(a.tmux, a.command, a.channel, a.message)
        return 0
    try:
        print(marina_discord_input.interrupt(a.channel, a.user, a.message))
        return 0
    except ms.SessionError as exc:
        print(str(exc), file=sys.stderr)
        return 1
