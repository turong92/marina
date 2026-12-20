"""공유 주소(view) — tailscale 로 공유 서버를 열고 닫는다"""
from __future__ import annotations

import json
import marina_daemon as mdm
import os
import shutil
import subprocess
import sys
import marina_room_store as mst


def _tailscale_bin() -> "str | None":
    """MARINA_TAILSCALE(테스트·고정 경로, 'none' = 없음) → PATH(데몬 PATH 포함) → macOS 앱 번들."""
    forced = os.environ.get("MARINA_TAILSCALE")
    if forced is not None:
        return forced if forced not in ("", "none") and os.access(forced, os.X_OK) else None
    found = shutil.which("tailscale", path=os.environ.get("PATH", "") + ":" + mdm.daemon_path())
    if found:
        return found
    app = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
    return app if os.access(app, os.X_OK) else None


def _tailscale_argv(ts: str) -> "list[str]":
    """맥에 오픈소스 tailscaled 와 Tailscale 앱이 같이 떠 있으면 --socket 없는 CLI 는 **앱**을 본다(2026-09-28 사고) —
    형 Funnel 은 tailscaled 쪽. MARINA_TAILSCALE_SOCKET 이 있으면 그것, 없으면 맥 기본 소켓이 있을 때 그것(runtime marina_remote 와 같은 규칙)."""
    sock = os.environ.get("MARINA_TAILSCALE_SOCKET") or ""
    if (not sock and not os.environ.get("MARINA_TAILSCALE") and sys.platform == "darwin"   # 고정 경로(테스트 등)면 자동 소켓 안 붙임
            and os.path.exists("/var/run/tailscaled.socket")):
        sock = "/var/run/tailscaled.socket"
    return [ts, "--socket", sock] if sock else [ts]


def cmd_view_setup(force: bool = False) -> int:
    """결과물 보기 서버(127.0.0.1:<port>)를 Tailscale Funnel(https 10000)로 공개하고 discord.json view.publicBase 를 저장한다.
    형이 허락한 뒤 한 번 실행한다 — 외부 공개 설정을 바꾸는 명령이라 자동으로 돌리지 않는다."""
    import marina_session as ms
    import marina_view
    ts = _tailscale_bin()
    if not ts:
        print("marina session: tailscale 을 찾지 못했어 — 설치한 뒤 다시 하거나, discord.json 의 view.publicBase 를 직접 적어 "
              f"(예: \"view\": {{\"port\": {marina_view.DEFAULT_PORT}, \"publicBase\": \"https://<맥>.ts.net:10000\"}})", file=sys.stderr)
        return 1
    cfg = ms.load_config()
    raw_port = (cfg.get("view") or {}).get("port") if isinstance(cfg.get("view"), dict) else None
    try:
        port = int(raw_port or marina_view.DEFAULT_PORT)
        if not 1 <= port <= 65535:
            raise ValueError(port)
    except (TypeError, ValueError):
        print(f"marina session: discord.json 의 view.port 가 올바른 포트 번호가 아니야: {raw_port!r}", file=sys.stderr)
        return 1
    target = f"http://127.0.0.1:{port}"
    if not force:      # 10000 에 이미 다른 매핑이 있으면 덮지 않는다(다른 서비스를 끊을 수 있다)
        try:
            fs = subprocess.run([*_tailscale_argv(ts), "funnel", "status", "--json"], capture_output=True, text=True, timeout=20)
            info = json.loads(fs.stdout or "{}")
        except (OSError, subprocess.SubprocessError, ValueError):
            info = {}
        web = info.get("Web") if isinstance(info, dict) and isinstance(info.get("Web"), dict) else {}
        tcp = info.get("TCP") if isinstance(info, dict) and isinstance(info.get("TCP"), dict) else {}
        proxies = [str(h.get("Proxy") or h.get("Path") or h.get("Text") or "?")
                   for k, v in web.items() if str(k).endswith(":10000") and isinstance(v, dict)
                   for h in (v.get("Handlers") or {}).values() if isinstance(h, dict)]
        if proxies and any(x.rstrip("/") != target for x in proxies):
            print(f"marina session: https 10000 에 이미 다른 Funnel 매핑이 있어: {', '.join(proxies)}\n"
                  "  덮으면 그 서비스가 끊겨 — 확인한 뒤 덮으려면 `marina-session view-setup --force`", file=sys.stderr)
            return 1
        if "10000" in tcp and not proxies:
            print("marina session: https 10000 이 이미 쓰이고 있는데 내용을 못 읽었어 — 확인한 뒤 덮으려면 `marina-session view-setup --force`", file=sys.stderr)
            return 1
    try:
        st = subprocess.run([*_tailscale_argv(ts), "status", "--json"], capture_output=True, text=True, timeout=20)
        dns = str((json.loads(st.stdout or "{}").get("Self") or {}).get("DNSName") or "").rstrip(".")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"marina session: tailscale 상태를 읽지 못했어: {exc}", file=sys.stderr)
        return 1
    if not dns:
        print("marina session: tailscale 이 로그인돼 있지 않아(DNSName 없음)", file=sys.stderr)
        return 1
    try:
        fr = subprocess.run([*_tailscale_argv(ts), "funnel", "--bg", "--https=10000", f"http://127.0.0.1:{port}"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"marina session: funnel 설정 실패: {exc}", file=sys.stderr)
        return 1
    if fr.returncode != 0:
        print(f"marina session: funnel 설정 실패: {(fr.stderr or fr.stdout or '').strip()[:300]}", file=sys.stderr)
        return 1
    base = f"https://{dns}:10000"
    cfg["view"] = dict(cfg["view"], port=port, publicBase=base) if isinstance(cfg.get("view"), dict) else {"port": port, "publicBase": base}
    mst.save_config(cfg)
    print(f"✓ 결과물 보기: {base}  (데몬이 127.0.0.1:{port} 를 열어 줘 — 데몬은 다음 한 바퀴 안에 반영)")
    ms._ensure_daemon_quiet()
    return 0


def cmd_view_revoke(target: str, all_in: str) -> int:
    import marina_view
    if not target and not all_in:
        print("marina session: view-revoke <토큰|파일 경로> 또는 --all-in <폴더>", file=sys.stderr)
        return 2
    n = marina_view.revoke(target or None, all_in or None)
    if not n:
        print("marina session: 끊을 링크가 없어", file=sys.stderr)
        return 1
    print(f"✓ 링크 {n}개 끊음")
    return 0


# 명령줄 입구 — marina_session.main 이 argparse 결과를 그대로 넘긴다
def cli_view_setup(a: Any) -> int:
    return cmd_view_setup(a.force)


def cli_view_revoke(a: Any) -> int:
    return cmd_view_revoke(a.target, a.all_in)
