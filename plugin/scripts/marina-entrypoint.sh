#!/usr/bin/env bash
# marina — 전역 dev 런처 + 관제 대시보드 진입점.
#
#   marina start|stop|restart|rebuild|clean-rebuild <svc..> # 현재 worktree(cwd) 의 서비스 (전체는 --all)
#   marina status | ports | logs [svc]       # 현재 worktree 상태/포트/로그
#   marina project {add|rm|ls|default|infer} # 프로젝트 레지스트리 (~/.marina/projects.json)
#   marina dashboard [start|stop|off|on|restart|status|open]# 전역 대시보드(:3900). 무인자 marina = dashboard start
#     off = stop + "꺼 둠" 표시(무인자 marina 가 안 띄움) · on = 표시 삭제 + start
#
# 스크립트는 모두 이 파일의 형제(scripts/) — 어디서 실행하든 위치독립.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SESSION="$SCRIPT_DIR/marina.sh"
DASHBOARD="$SCRIPT_DIR/marina-dashboard.sh"
ATTACH="$SCRIPT_DIR/attach-detached-subrepos.sh"
RESOLVE="$SCRIPT_DIR/marina-resolve.sh"
CLI="$SCRIPT_DIR/marina_cli.py"
AUTH_CLI="$SCRIPT_DIR/marina_auth_cli.py"
REMOTE_CLI="$SCRIPT_DIR/marina_remote_cli.py"
DOCKER_GC_CLI="$SCRIPT_DIR/marina_docker_gc_cli.py"
TRANSCRIPT_GC_CLI="$SCRIPT_DIR/marina_transcript_gc.py"
WORKLOG_CLI="$SCRIPT_DIR/marina_worklog.py"
CHAIN_CLI="$SCRIPT_DIR/marina_chain_cli.py"
# shellcheck source=/dev/null
source "$RESOLVE"

dashboard_bind_value() {
  local key="$1" fallback="$2" value="" file="${MARINA_HOME:-$HOME/.marina}/dashboard-bind.env"
  case "$key" in
    MARINA_CONTROL_HOST) value="${MARINA_CONTROL_HOST:-}" ;;
    MARINA_CONTROL_PORT) value="${MARINA_CONTROL_PORT:-}" ;;
  esac
  if [[ -z "$value" && -f "$file" ]]; then
    value="$(sed -n "s/^${key}=//p" "$file" | tail -n 1)"
  fi
  printf '%s' "${value:-$fallback}"
}

dashboard_control_host() { dashboard_bind_value MARINA_CONTROL_HOST localhost; }
dashboard_control_port() { dashboard_bind_value MARINA_CONTROL_PORT 3900; }

exec_session_with_env() {
  local py="${MARINA_PYTHON:-}"
  [[ -n "$py" ]] || py="$(command -v python3 || echo /usr/bin/python3)"
  exec "$py" "$CLI" exec "$@"
}

usage() {
  cat <<'EOF'
usage (marina = 전역 CLI):
  실행 (현재 worktree — 서비스명 그대로, 전체는 --all):
    marina start|stop|restart|rebuild|clean-rebuild <svc> # 예: marina rebuild web · 전체: marina start --all
    marina status | ports | logs [svc]
  프로젝트 등록 (~/.marina/projects.json — 위치 무관):
    marina project add <path> --compose <file>      # 기존 docker-compose 로 등록 (또는 대시보드 위저드)
    marina project add <path> --external name=path  # 외부 git 레포를 서비스로 (워크트리마다 격리)
    marina project ls | rm <id> | default <id> a,b,c | infer <path>
  워크트리 (작업 시작 — 브랜치명 지정 생성 + 서브레포 미러):
    marina worktree create <branch> [base] [--project <id>]
  Discord 세션 — 선택 기능, ~/.marina/discord.json 설정 시 (워크트리 = 채널 = tmux claude · 채팅방·로비):
    marina session new <프로젝트> <작업> [--from <대화ID>] | new chat <이름> [--title] [--from <대화ID>] | lobby [<프로젝트>]
    marina session ls | attach | start [--all] | stop | rm <세션> | room-send [--wake] <대상 방> <글>   # 개발 방끼리 말 걸기(잠든 방은 보관, --wake 면 깨움)
  게이트웨이 (호스트 브라우저 → <wt>.<proj>.localhost, 보통 start 시 자동 기동):
    marina gateway start|stop|status|config|install|uninstall
  링크 (main checkout 의 deps·빌드산출물·설정을 워크트리로):
    marina link
  엮기 덮어쓰기 (이 워크트리만 — 기본은 프로젝트 x-marina.forward, 다음 start 부터):
    marina forward [<포트> <host|서비스명|호스트:포트> | <포트> --reset]
  터미널 넘기기 (사람이 직접 실행해야 하는 명령 — 링크를 열면 이 워크트리 셸에 입력만 해 두고 Enter 는 사람이):
    marina term-request <명령> [--why <이유>]        # 1회용 15분 링크 주소 한 줄 출력
    marina plane setup | sync [--dry-run] | status | key-save   # Plane 일감 연동 (key-save 는 환경 변수 PLANE_API_KEY 를 파일로)
  docker GC (워크트리에 안 묶인 산출물 — 빌드캐시·dangling 이미지·익명 볼륨·e2e 잔재, 데몬이 정책 주기로 자동 실행):
    marina docker gc [--dry-run] [--now] [--json]   # 인자 없으면 주기가 됐을 때만 실행
    marina docker gc status | policy [<key> <value>] # 정책: ~/.marina/docker-gc.json
  클로드 대화 기록 GC (~/.claude/projects — 30일 지난 건 gzip 보관, 보관본 90일 지나면 삭제; 데몬이 주기 실행, 첫 주기는 예고만):
    marina transcripts gc [--dry-run] [--json]      # 기준: MARINA_TRANSCRIPT_{ARCHIVE_DAYS,DELETE_DAYS,MAX_ITEMS,MAX_BYTES}
  업무일지·반복 지적 (모든 방 대화 기록을 스크립트로 거르고 요약만 haiku — ~/.marina/worklog/, 데몬이 매일 04시 이후·월요일엔 지적도; MARINA_WORKLOG=0 으로 끔):
    marina worklog daily [--date YYYY-MM-DD] [--dry-run]    # 기본 어제. dry-run 은 요약기를 안 부르고 추린 원문만 출력
    marina worklog corrections [--days 7] [--dry-run]       # 형이 반복한 지적 집계 → 훅·규칙 후보
  고아 프로세스 (Claude 세션이 남긴 ppid=1 고아 — 데몬이 주기적으로 같은 판정으로 정리):
    marina reap [--dry-run] [--min-age-hours N]     # 로그: ~/.marina/reaper.log · MARINA_REAPER=0 으로 끔
  dashboard (:3900):
    marina dashboard [start|stop|off|on|restart|status|open]    # 무인자 marina = dashboard start · off = stop + 꺼 둠 표시(무인자 marina 가 안 띄움) · on = 표시 삭제 + start
  mobile:
    marina mobile enable|url|address|open|token|rotate|status|doctor|disable [host-or-base-url]
  accounts:
    marina auth status|reset-admin|disable
    marina user list|add|approve|reject|disable|reset-password
    marina remote status|serve|funnel|off
  runtime (컨테이너가 도는 기계 — 전역 < 프로젝트 < 워크트리):
    marina runtime use [<ssh://user@host>] | local | inherit | status   [--global | --project [<id>]]
  setup: marina attach | install-cli | uninstall-cli
EOF
}

print_dashboard_url() {
  echo
  echo "Dashboard: http://$(dashboard_control_host):$(dashboard_control_port)"
  echo
}

mobile_token_file() { echo "${MARINA_HOME:-$HOME/.marina}/mobile-token"; }

mobile_ensure_token() {
  local f; f="$(mobile_token_file)"
  mkdir -p "$(dirname "$f")"
  if [[ -s "$f" ]]; then
    head -n 1 "$f"
    return
  fi
  "${MARINA_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}" - <<'PY' > "$f"
import secrets
print(secrets.token_urlsafe(32))
PY
  chmod 600 "$f" 2>/dev/null || true
  head -n 1 "$f"
}

mobile_rotate_token() {
  local f; f="$(mobile_token_file)"
  mkdir -p "$(dirname "$f")"
  "${MARINA_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}" - <<'PY' > "$f"
import secrets
print(secrets.token_urlsafe(32))
PY
  chmod 600 "$f" 2>/dev/null || true
  head -n 1 "$f"
}

mobile_detect_host() {
  if [[ -n "${MARINA_MOBILE_HOST:-}" ]]; then
    echo "$MARINA_MOBILE_HOST"
    return
  fi
  local host; host="$(dashboard_control_host)"
  local guess
  case "$host" in
    localhost|127.*|::1|0.0.0.0|::|"")
      if command -v tailscale >/dev/null 2>&1; then
        guess="$(tailscale ip -4 2>/dev/null | head -n 1 || true)"
        [[ -n "$guess" ]] && { echo "$guess"; return; }
      fi
      guess="$(hostname -f 2>/dev/null || hostname 2>/dev/null || true)"
      echo "${guess:-localhost}"
      ;;
    *)
      echo "$host"
      ;;
  esac
}

mobile_base_url() {
  local host="${1:-}" port
  [[ -n "$host" ]] || host="$(mobile_detect_host)"
  if [[ "$host" == *"://"* ]]; then
    host="${host%/}"
    host="${host%/mobile}"
    echo "${host%/}"
  else
    port="$(dashboard_control_port)"
    echo "http://$host:$port"
  fi
}

mobile_print_address() {
  echo "$(mobile_base_url "${1:-}")/mobile"
}

mobile_print_url() {
  local token
  token="$(mobile_ensure_token)"
  echo "$(mobile_print_address "${1:-}")?token=$token"
}

mobile_access_hint() {
  local host port; host="$(dashboard_control_host)"; port="$(dashboard_control_port)"
  case "$host" in
    localhost|127.*|::1)
      echo "phone access: local-only dashboard bind ($host:$port). Use Tailscale/tunnel, or restart dashboard with MARINA_CONTROL_HOST=0.0.0.0 on a trusted network."
      ;;
    0.0.0.0|::|"")
      echo "phone access: network-bind dashboard ($host:$port). Keep it behind Tailscale/VPN/tunnel or a trusted network; only /mobile accepts the mobile token remotely."
      ;;
    *)
      echo "phone access: custom dashboard host ($host:$port). Make sure the phone can resolve and reach that host; prefer Tailscale/VPN/tunnel."
      ;;
  esac
}

mobile_print_status() {
  local host="${1:-}" f
  f="$(mobile_token_file)"
  if [[ -s "$f" ]]; then
    echo "mobile enabled token=$f"
    echo "address=$(mobile_print_address "$host")"
    echo "login-url=$(mobile_print_url "$host")"
    mobile_access_hint
  else
    echo "mobile disabled"
    echo "address=$(mobile_print_address "$host")"
    mobile_access_hint
  fi
}

mobile_probe_dashboard() {
  local host port base code; host="$(dashboard_control_host)"; port="$(dashboard_control_port)"
  case "$host" in
    0.0.0.0|::|"") host="127.0.0.1" ;;
  esac
  base="http://$host:$port"
  if ! command -v curl >/dev/null 2>&1; then
    echo "dashboard-http=unknown reason=curl-missing url=$base/mobile"
    return
  fi
  # /mobile 화면은 보관 폴더로 갔다(plugin/attic). 대시보드가 살아 있는지는 토큰 API 의 403(토큰 없음)으로 본다.
  code="$(curl -s -o /dev/null -w '%{http_code}' "$base/mobile/api/state" 2>/dev/null || true)"
  if [[ "$code" == "200" || "$code" == "403" ]]; then
    echo "dashboard-http=ok url=$base/mobile"
  else
    echo "dashboard-http=fail status=${code:-000} url=$base/mobile"
  fi
}

bare_marina=0; [[ -z "${1:-}" ]] && bare_marina=1
command="${1:-dashboard}"
shift || true

case "$command" in
  remote)
    # 런타임 타깃(use|inherit)은 `marina runtime` 로 옮겼다 — 이 명령은 Tailscale funnel 도구다. 안 알리면 argparse 에러만 본다.
    case "${1:-}" in
      use|inherit)
        echo "런타임 타깃은 \`marina runtime $*\` 로 옮겼다 (marina remote 는 Tailscale funnel 도구: status|serve|funnel|off)" >&2
        exit 2 ;;
    esac
    exec "${MARINA_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}" "$REMOTE_CLI" "$@"
    ;;
  docker)
    # 도커 GC — 워크트리에 안 묶인 산출물(빌드캐시·dangling·익명 볼륨·e2e 잔재) 정책 정리. 데몬이 주기 실행, 여기선 수동/정책.
    exec "${MARINA_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}" "$DOCKER_GC_CLI" "$@"
    ;;
  transcripts)
    # 클로드 대화 기록 보관·삭제 GC — 데몬이 주기 실행, 여기선 수동/dry-run.
    exec "${MARINA_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}" "$TRANSCRIPT_GC_CLI" "$@"
    ;;
  worklog)
    # 업무일지·반복 지적 — 대화 기록을 스크립트로 거르고 요약만 작은 모델로. 데몬이 하루 한 번(월요일엔 지적도) 실행, 여기선 수동/dry-run.
    exec "${MARINA_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}" "$WORKLOG_CLI" "$@"
    ;;
  chain)
      exec "${MARINA_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}" "$CHAIN_CLI" "$@"
      ;;
  auth|user)
    exec "${MARINA_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}" "$AUTH_CLI" "$command" "$@"
    ;;
  project|worktree|gateway|link|reap|session|forward|term-request|plane|slice|code)
    # 그룹 → marina.sh dispatch 로 위임 (project {add|rm|ls|...} · worktree create · gateway {start|...} · link)
    # worktree/gateway 누락이 "설치 shim 은 이 명령 없음" 증상의 원인이었음(도그푸드에서 발견)
    "$SESSION" "$command" "$@"
    ;;
  start|stop|restart|rebuild|clean-rebuild)
    # bare 서비스명(web)을 marina.sh 가 받는 --flag 로 변환. 이미 --(--all 등)는 그대로 패스.
    # 무인자는 변환 결과도 빈 인자 → marina.sh 무인자 가드(usage·exit 2)에 위임.
    lifecycle_args=()
    for arg in "$@"; do
      case "$arg" in
        --*) lifecycle_args+=("$arg") ;;
        *)   lifecycle_args+=("--$arg") ;;
      esac
    done
    exec_session_with_env "$command" ${lifecycle_args[@]+"${lifecycle_args[@]}"}
    ;;
  runtime)
    # root 를 start|stop|status 와 같은 방식으로 푼다(서브레포 cwd → 워크스페이스 루트). 그냥 위임하면 서브레포 폴더에 세션 설정이 써진다.
    exec_session_with_env runtime "$@"
    ;;
  status|ports|logs)
    # 변환 불요(단일/무인자)
    exec_session_with_env "$command" "$@"
    ;;
  dashboard)
    # "꺼 둠" 표시 — 사람이 친 `marina dashboard off` 만 만들고(stop 은 원래대로 표시 없음), on·명시적 start|restart 가 지운다.
    dashboard_off_mark="${MARINA_HOME:-$HOME/.marina}/dashboard-off"
    if [[ "$bare_marina" == 1 && -e "$dashboard_off_mark" ]]; then
      echo "대시보드는 꺼 둠 — 켜려면 marina dashboard start"
      usage
      exit 0
    fi
    case "${1:-start}" in
      start|"") rm -f "$dashboard_off_mark"; "$DASHBOARD" start; print_dashboard_url ;;
      stop)     "$DASHBOARD" stop ;;
      off)      "$DASHBOARD" stop
                if [[ "${MARINA_DRY_RUN:-}" != "1" ]]; then mkdir -p "$(dirname "$dashboard_off_mark")"; : > "$dashboard_off_mark"; fi ;;
      on)       rm -f "$dashboard_off_mark"; "$DASHBOARD" start; print_dashboard_url ;;
      restart)  rm -f "$dashboard_off_mark"; "$DASHBOARD" restart; print_dashboard_url ;;
      status)   "$DASHBOARD" status ;;
      open)     shift; exec "$0" open ;;
      *) echo "usage: marina dashboard {start|stop|off|on|restart|status|open}" >&2; exit 2 ;;
    esac
    ;;
  runtimed)
    exec bash "$SCRIPT_DIR/marina-runtimed.sh" "${@:-status}"
    ;;
  mobile)
    case "${1:-url}" in
      enable)
        shift || true
        url="$(mobile_print_url "${1:-}")"
        echo "mobile enabled"
        echo "$url"
        echo
        mobile_access_hint
        ;;
      url|"")
        shift || true
        mobile_print_url "${1:-}"
        ;;
      address)
        shift || true
        mobile_print_address "${1:-}"
        ;;
      open)
        shift || true
        url="$(mobile_print_address "${1:-}")"
        if command -v open >/dev/null 2>&1; then open "$url"
        elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$url"
        else echo "$url"
        fi
        ;;
      token)
        mobile_ensure_token
        ;;
      rotate)
        shift || true
        new_token="$(mobile_rotate_token)"
        echo "mobile token rotated"
        echo "token=$new_token"
        mobile_print_url "${1:-}"
        echo
        mobile_access_hint
        ;;
      status)
        shift || true
        mobile_print_status "${1:-}"
        ;;
      doctor)
        shift || true
        echo "mobile doctor"
        mobile_print_status "${1:-}"
        mobile_probe_dashboard
        ;;
      disable)
        rm -f "$(mobile_token_file)"
        echo "mobile disabled"
        ;;
      *) echo "usage: marina mobile {enable|url|address|open|token|rotate|status|doctor|disable} [host-or-base-url]" >&2; exit 2 ;;
    esac
    ;;
  open)
    url="http://$(dashboard_control_host):$(dashboard_control_port)"
    if command -v open >/dev/null 2>&1; then open "$url"        # macOS
    elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$url"  # Linux
    else echo "$url"
    fi
    ;;
  attach|prepare)
    "$ATTACH"
    ;;
  -h|--help|help)
    usage
    ;;
  install-cli)
    bindir="${MARINA_BIN_DIR:-$HOME/.local/bin}"; target="$bindir/marina"
    if [[ -e "$target" ]] && ! grep -q 'AUTO-GENERATED by marina' "$target" 2>/dev/null && [[ "${1:-}" != "--force" ]]; then
      echo "error: $target exists and is not a marina shim (use --force)" >&2; exit 1
    fi
    marina_emit_launcher "$target" entrypoint
    echo "installed: $target"
    case ":$PATH:" in
      *":$bindir:"*) : ;;
      *) echo; echo "note: $bindir is not on PATH. Add:"; echo "  export PATH=\"$bindir:\$PATH\"" ;;
    esac
    ;;
  uninstall-cli)
    target="${MARINA_BIN_DIR:-$HOME/.local/bin}/marina"
    if [[ -e "$target" ]] && grep -q 'AUTO-GENERATED by marina' "$target" 2>/dev/null; then
      rm -f "$target"; echo "removed: $target"
    else
      echo "nothing to remove (not a marina shim): $target"
    fi
    ;;
  *)
    echo "error: unknown command: $command" >&2
    usage >&2
    exit 1
    ;;
esac
