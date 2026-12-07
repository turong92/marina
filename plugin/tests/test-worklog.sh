#!/usr/bin/env bash
# 업무일지·반복 지적 — `marina worklog daily|corrections` + 데몬 틱(auto_tick).
# 원본은 스크립트로 거르고(사람/방끼리/도구결과 구분·날짜 경계·글자 상한), 요약만 요약기에 맡긴다.
# 실 ~/.claude·~/.codex·~/.marina 는 절대 안 읽는다: HOME·CLAUDE_CONFIG_DIR·CODEX_HOME·MARINA_HOME 을 전부 임시로 세운다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # MARINA_HOME 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ENTRY="$HERE/../scripts/marina-entrypoint.sh"
SCRIPTS="$HERE/../scripts"
TMP="$(mktemp -d)"; trap 'rm -rf "${TMP:?}"' EXIT
export HOME="$TMP/home" CLAUDE_CONFIG_DIR="$TMP/claude" CODEX_HOME="$TMP/codex" TZ=Asia/Seoul
export MARINA_WORKLOG=1
unset MARINA_WORKLOG_SUMMARIZER
mkdir -p "$HOME" "$MARINA_HOME/worklog"
# 옵트인 설정 — users 의 Discord 글만 형. room 은 비워 알림은 안 보낸다
printf '{"enabled": true, "users": ["me"], "room": ""}' > "$MARINA_HOME/worklog/config.json"
fail() { echo "FAIL: $1"; exit 1; }
has() { printf '%s' "$1" | grep -qF -- "$2" || fail "없어야 할 게 빠짐: $2 — $3"; }
hasnt() { if printf '%s' "$1" | grep -qF -- "$2"; then fail "들어오면 안 됨: $2 — $3"; fi; }
w() { bash "$ENTRY" worklog "$@"; }
D=2026-12-05
WL="$MARINA_HOME/worklog"

# 요약기 대역 — 받은 입력을 .in 으로 남기고, 실행 횟수를 센다
printf '#!/bin/sh\ncat > "%s/sum.in"\necho x >> "%s/sum.count"\necho FAKE-SUMMARY\n' "$TMP" "$TMP" > "$TMP/sum-ok.sh"
printf '#!/bin/sh\ncat >/dev/null\nexit 1\n' > "$TMP/sum-bad.sh"
chmod +x "$TMP/sum-ok.sh" "$TMP/sum-bad.sh"

# 가짜 레포 — 그날 커밋 하나
REPO="$TMP/repo"; mkdir -p "$REPO"
git -C "$REPO" init -q
git -C "$REPO" config user.email t@t
git -C "$REPO" -c user.name=t -c user.email=t@t commit -q --allow-empty -m "feat: 그날의커밋" --date="2026-12-05T12:00:00+0900"
GIT_COMMITTER_DATE="2026-12-05T12:00:00+0900" git -C "$REPO" -c user.name=t -c user.email=t@t commit -q --allow-empty --amend -m "feat: 그날의커밋" --date="2026-12-05T12:00:00+0900"

python3 - "$CLAUDE_CONFIG_DIR/projects" "$CODEX_HOME/sessions" "$MARINA_HOME/worklog/.run" "$REPO" "$TMP/other-proj" <<'PY'
import json, os, re, sys, time
from datetime import datetime, timedelta
PROJ, CODEX, RUN, REPO, CW = sys.argv[1:]
def line(o): return json.dumps(o, ensure_ascii=False, separators=(",", ":")) + "\n"
def cu(ts, content, cwd): return line({"type": "user", "timestamp": ts, "cwd": cwd, "isSidechain": False, "message": {"role": "user", "content": content}})
def ca(ts, blocks, cwd): return line({"type": "assistant", "timestamp": ts, "cwd": cwd, "message": {"role": "assistant", "content": blocks}})
def put(path, text, mtime):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text); os.utime(path, (mtime, mtime))
new = datetime(2026, 12, 6, 12).timestamp(); old = datetime(2026, 11, 1).timestamp()
SID1 = "bbbbbbbb-0000-4000-8000-000000000001"
body = ""
body += cu("2026-12-04T14:59:00.000Z", "어제말", REPO)                                   # 현지 12-04 23:59 — 전날
body += cu("2026-12-05T01:00:00.000Z", '<channel source="plugin:discord:discord" chat_id="1" user="me">\n내용A\n</channel>', REPO)
body += cu("2026-12-05T02:00:00.000Z", [{"type": "text", "text": "터미널에서 친 말B"}], REPO)
body += cu("2026-12-05T02:10:00.000Z", "[마리나 · ovation/foo 방에서] 방끼리C", REPO)
body += cu("2026-12-05T02:20:00.000Z", "<system-reminder>시스템알림X</system-reminder>", REPO)
body += cu("2026-12-05T02:30:00.000Z", [{"type": "tool_result", "tool_use_id": "t", "content": "도구결과Y"}], REPO)
body += cu("2026-12-05T02:40:00.000Z", "[마리나] 예약된 지시야 브리핑Z", REPO)
body += ca("2026-12-05T03:00:00.000Z", [{"type": "tool_use", "id": "t", "name": "mcp__plugin_discord_discord__reply", "input": {"chat_id": "1", "text": "답변D"}},
                                        {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "ls 비답변"}}], REPO)
body += cu("2026-12-05T04:00:00.000Z", '<channel source="plugin:discord:discord" chat_id="1" user="me">\n또 안 했네 ;;\n</channel>', REPO)
body += cu("2026-12-05T04:10:00.000Z", '<channel source="plugin:discord:discord" chat_id="2" user="other">\n남의말(비서방)\n</channel>', REPO)
body += cu("2026-12-05T04:20:00.000Z", "비밀 sk-abcdefghijklmnopqrstuvwx 와 BW_SESSION=zzzTOPSECRET 와 password=hunter2 끝", REPO)
# 실제 Discord 글은 isMeta 로 기록되거나, 일하는 중에 오면 대기열(queued_command 첨부 → 나중에 user 줄로 한 번 더)로 남는다(2026-12-07: 둘 다 버려 7일 23건만 잡힘)
meta = json.loads(cu("2026-12-05T05:00:00.000Z", '<channel source="plugin:discord:discord" chat_id="1" message_id="91" user="me">\n메타디스코드E\n</channel>', REPO)); meta["isMeta"] = True
body += line(meta)
metat = json.loads(cu("2026-12-05T05:01:00.000Z", "메타비디스코드F", REPO)); metat["isMeta"] = True
body += line(metat)
QTXT = '<channel source="plugin:discord:discord" chat_id="1" message_id="92" user="me">\n대기열말G\n</channel>'
body += line({"type": "queue-operation", "operation": "enqueue", "timestamp": "2026-12-05T05:10:00.000Z", "content": QTXT})
body += line({"type": "attachment", "timestamp": "2026-12-05T05:11:00.000Z", "cwd": REPO, "isSidechain": False, "attachment": {"type": "queued_command", "prompt": QTXT}})
body += cu("2026-12-05T05:12:00.000Z", QTXT, REPO)
# 흔한 경우: 대기열 첨부만 있고 뒤따르는 user 줄이 없다(실측 529건 중 520건)
body += line({"type": "attachment", "timestamp": "2026-12-05T05:20:00.000Z", "cwd": REPO, "isSidechain": False, "attachment": {"type": "queued_command",
              "prompt": '<channel source="plugin:discord:discord" chat_id="1" message_id="93" user="me">\n대기열만H\n</channel>'}})
# 그림이 붙은 대기열 글 — prompt 가 블록 목록
body += line({"type": "attachment", "timestamp": "2026-12-05T05:21:00.000Z", "cwd": REPO, "isSidechain": False, "attachment": {"type": "queued_command",
              "prompt": [{"type": "image", "source": {"data": "BASE64JUNK"}}, {"type": "text", "text": "그림과함께I"}]}})
# 다른 글인데 본문이 같다(ㄱㄱ 두 번) — message_id 로 가른다
body += cu("2026-12-05T05:30:00.000Z", '<channel source="plugin:discord:discord" chat_id="1" message_id="94" user="me">\n같은말J ;;\n</channel>', REPO)
body += cu("2026-12-05T05:40:00.000Z", '<channel source="plugin:discord:discord" chat_id="1" message_id="95" user="me">\n같은말J ;;\n</channel>', REPO)
body += cu("2026-12-05T15:00:00.000Z", "내일말", REPO)                                  # 현지 12-06 00:00 — 다음날(경계 제외)
put(f"{PROJ}/-proj-a/{SID1}.jsonl", body, new)
# claude -p(sdk-cli) 세션 — 터미널 글은 사람이 아니다, 단 허용 사용자의 Discord 태그는 센다
sdk = json.loads(cu("2026-12-05T02:00:00.000Z", "SDK가받은말", REPO)); sdk["entrypoint"] = "sdk-cli"
sdk2 = json.loads(cu("2026-12-05T02:01:00.000Z", '<channel source="plugin:discord:discord" chat_id="1" user="me">\nSDK디스코드말\n</channel>', REPO)); sdk2["entrypoint"] = "sdk-cli"
put(f"{PROJ}/-proj-sdk/aaaaaaaa-0000-4000-8000-0000000000aa.jsonl", line(sdk) + line(sdk2), new)
# 서브에이전트 기록 — 대상 아님
put(f"{PROJ}/-proj-a/{SID1}/subagents/agent-1.jsonl", cu("2026-12-05T02:00:00.000Z", "서브에이전트말", REPO), new)
# 그날 말이 들었지만 마지막 수정이 한참 전 — mtime 으로 거른다
put(f"{PROJ}/-proj-old/cccccccc-0000-4000-8000-000000000002.jsonl", cu("2026-12-05T02:00:00.000Z", "옛파일말", REPO), old)
# 요약기 전용 폴더 — 자기 기록이 일지에 섞이면 안 된다
run_dir = re.sub(r"[^A-Za-z0-9]", "-", RUN)
put(f"{PROJ}/{run_dir}/dddddddd-0000-4000-8000-000000000003.jsonl", cu("2026-12-05T02:00:00.000Z", "요약기말", RUN), new)
# 코덱스 exec 세션 — 터미널 글 제외
ex_body = line({"timestamp": "2026-12-05T01:00:00.000Z", "type": "session_meta", "payload": {"type": "session_meta", "cwd": REPO, "originator": "codex_exec"}})
ex_body += line({"timestamp": "2026-12-05T02:00:00.000Z", "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "exec로온말"}]}})
put(f"{CODEX}/2026/12/05/rollout-2026-12-05T10-00-00-eeeeeeee-0000-4000-8000-0000000000ee.jsonl", ex_body, new)
# 코덱스
def cx(ts, payload, typ="response_item"): return line({"timestamp": ts, "type": typ, "payload": payload})
cbody = cx("2026-12-04T10:00:00.000Z", {"type": "session_meta", "cwd": REPO, "id": "x"}, "session_meta")
cbody += cx("2026-12-05T02:00:00.000Z", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md instructions\n\n<INSTRUCTIONS>규칙규칙</INSTRUCTIONS>"}]})
cbody += cx("2026-12-05T02:01:00.000Z", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "코덱스사람말"}]})
cbody += cx("2026-12-05T02:02:00.000Z", {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "코덱스비서말"}]})
put(f"{CODEX}/2026/12/05/rollout-2026-12-05T11-00-00-eeeeeeee-0000-4000-8000-000000000004.jsonl", cbody, new)
# 반복 지적용 — 지금 기준 이틀 전(현지 정오)
t = (datetime.now().replace(hour=12, minute=0, second=0, microsecond=0) - timedelta(days=2)).astimezone()
def ts(minutes): return (t + timedelta(minutes=minutes)).astimezone(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
cb = cu(ts(0), "왜 이걸 또 건드렸어 지적1", CW)
cb += cu(ts(1), '<channel source="plugin:discord:discord" chat_id="1" user="me">\n그건 하지 말라고 지적2\n</channel>', CW)
cb += cu(ts(2), "좋아 그대로 진행해 평범", CW)
cb += cu(ts(3), "[마리나 · a/b 방에서] 왜 방끼리지적", CW)
cb += ca(ts(4), [{"type": "tool_use", "id": "t", "name": "mcp__plugin_discord_discord__reply", "input": {"chat_id": "1", "text": "왜 그랬냐면 답변지적"}}], CW)
put(f"{PROJ}/-proj-c/ffffffff-0000-4000-8000-000000000005.jsonl", cb, time.time())
PY

# ── 1. 추출: dry-run 은 파일을 안 만든다 + 사람/방끼리/도구결과 구분 + 날짜 경계 + mtime·서브에이전트·요약기 폴더 제외
out="$(w daily --date "$D" --dry-run 2>/dev/null)"
has "$out" "내용A" "디스코드 사람 메시지"
has "$out" "터미널에서 친 말B" "터미널 사람 메시지"
has "$out" "방끼리C" "방끼리 글은 표시만 다르게 들어간다"
has "$out" "방끼리" "방끼리 표시"
has "$out" "답변D" "에이전트 Discord 답"
has "$out" "그날의커밋" "그날 git 커밋"
has "$out" "코덱스사람말" "코덱스 사람 메시지"
hasnt "$out" "남의말" "config.users 밖 Discord 사용자 글은 일지에도 안 넣는다"
hasnt "$out" "SDK가받은말" "sdk-cli 세션의 터미널 글"
has "$out" "SDK디스코드말" "sdk-cli 라도 허용 사용자 Discord 태그는 형"
hasnt "$out" "exec로온말" "codex_exec 세션의 사용자 글"
hasnt "$out" "TOPSECRET" "BW_SESSION 가림"
hasnt "$out" "hunter2" "password= 가림"
hasnt "$out" "abcdefghijklmnopqrstuvwx" "sk- 키 가림"
has "$out" "[가림]" "가림 표시"
hasnt "$out" "도구결과Y" "tool_result"
hasnt "$out" "시스템알림X" "system-reminder"
hasnt "$out" "브리핑Z" "[마리나] 알림"
hasnt "$out" "비답변" "Discord 답이 아닌 도구 호출"
has "$out" "메타디스코드E" "isMeta 로 기록된 Discord 글도 형의 말"
hasnt "$out" "메타비디스코드F" "isMeta 인 Discord 밖 글은 여전히 제외"
has "$out" "대기열말G" "대기열(queued_command)로 남은 Discord 글"
[ "$(printf '%s' "$out" | grep -o "대기열말G" | wc -l | tr -d ' ')" = "1" ] || fail "대기열 글이 겹쳐 들어감(첨부·enqueue·user 줄)"
has "$out" "대기열만H" "뒤따르는 user 줄 없는 대기열 글"
has "$out" "그림과함께I" "블록 목록 prompt 의 글"
hasnt "$out" "BASE64JUNK" "블록 목록 prompt 를 문자열로 뭉개지 않는다"
python3 - "$SCRIPTS" "$CLAUDE_CONFIG_DIR/projects" <<'PY' || fail "message_id 로 중복 판단"
import sys
from datetime import datetime
sys.path.insert(0, sys.argv[1])
import marina_worklog as wl
ex = wl.collect(datetime(2026, 12, 5), datetime(2026, 12, 6), kinds=("discord",))
texts = [t for s in ex["sessions"] for _, _, t in s["items"]]
assert texts.count("같은말J ;;") == 2, texts       # 다른 글(message_id 94·95)은 둘 다
assert texts.count("대기열말G") == 1, texts         # 같은 글(첨부·user 줄)은 한 번
PY
hasnt "$out" "어제말" "날짜 경계(전날 23:59)"
hasnt "$out" "내일말" "날짜 경계(다음날 00:00)"
hasnt "$out" "옛파일말" "mtime 이 그날 이전인 파일"
hasnt "$out" "서브에이전트말" "subagents/"
hasnt "$out" "요약기말" "요약기 전용 cwd 폴더"
hasnt "$out" "규칙규칙" "코덱스 AGENTS.md 주입"
hasnt "$out" "코덱스비서말" "코덱스 assistant 말"
[ ! -e "$WL/$D.md" ] || fail "dry-run 이 파일을 만들었다"

# ── 2. 글자 상한 — 세션당·전체
python3 - "$SCRIPTS" "$TMP/repo" <<'PY' || fail "글자 상한"
import sys
sys.path.insert(0, sys.argv[1])
import marina_worklog as wl
mk = lambda n, k: {"src": "claude", "id": n, "cwd": sys.argv[2], "project": "p", "wt": n,
                   "items": [("2026-12-05T01:%02d:00.000Z" % i, "discord", "가" * 280 + str(i)) for i in range(k)]}
ex = {"sessions": [mk("s1", 40), mk("s2", 40), mk("s3", 40)], "commits": {}}
raw = wl.render_raw(ex, "2026-12-05", per_session=1000, total=2500)
assert len(raw) < 2500 + 800, len(raw)
assert "생략" in raw
one = wl.render_raw({"sessions": [mk("s1", 40)], "commits": {}}, "2026-12-05", per_session=1000, total=100000)
assert len(one) < 1000 + 600, len(one)
PY

# ── 3. 요약기 대체 env — 입력이 요약기에 가고, 결과가 파일에 600/700 으로 저장
MARINA_WORKLOG_SUMMARIZER="$TMP/sum-ok.sh" w daily --date "$D" >/dev/null
[ -f "$WL/$D.md" ] || fail "일지 파일 없음"
has "$(cat "$WL/$D.md")" "FAKE-SUMMARY" "요약 결과 저장"
has "$(cat "$TMP/sum.in")" "내용A" "요약기 입력에 추린 원문"
has "$(cat "$TMP/sum.in")" "3줄" "일지 지시문(맨 위 3줄 요약)"
[ "$(stat -f %Lp "$WL/$D.md")" = "600" ] || fail "파일 권한 600 아님"
[ "$(stat -f %Lp "$WL")" = "700" ] || fail "폴더 권한 700 아님"

# ── 4. 요약기가 실패하면 추린 원문만 저장
MARINA_WORKLOG_SUMMARIZER="$TMP/sum-bad.sh" w daily --date "$D" >/dev/null
has "$(cat "$WL/$D.md")" "내용A" "요약 실패 시 원문 저장"
has "$(cat "$WL/$D.md")" "요약 실패" "실패 표시"
hasnt "$(cat "$WL/$D.md")" "FAKE-SUMMARY" "이전 요약 흔적"

# ── 5. 반복 지적 필터 — 질책 표현이 든 사람 메시지만
out="$(w corrections --days 7 --dry-run 2>/dev/null)"
has "$out" "지적1" "왜 + 사람 터미널"
has "$out" "지적2" "하지 말 + 디스코드"
hasnt "$out" "평범" "질책 표현 없는 메시지"
hasnt "$out" "방끼리지적" "방끼리 글은 형 지적이 아니다"
hasnt "$out" "답변지적" "에이전트 답은 형 지적이 아니다"

# ── 5b. 옵트인 — config 가 없으면 daily·corrections 모두 안 돈다 / 빈 요약기 argv 는 실패로 처리
mv "$MARINA_HOME/worklog/config.json" "$TMP/config.bak"
rm -f "$MARINA_HOME/worklog-state.json" "$TMP/sum.count"
r="$(MARINA_WORKLOG_SUMMARIZER="$TMP/sum-ok.sh" python3 -c "
import sys; sys.path.insert(0, '$SCRIPTS')
from datetime import datetime
import marina_worklog as wl
print(wl.auto_tick(datetime(2026, 12, 7, 5, 0), primary=True))")"
[ "$r" = "skipped:off" ] || fail "config 없으면 skipped:off: $r"
[ ! -e "$TMP/sum.count" ] || fail "config 없는데 요약기를 불렀다"
mv "$TMP/config.bak" "$MARINA_HOME/worklog/config.json"
python3 - "$SCRIPTS" <<'PY' || fail "빈 요약기 argv"
import os, sys
sys.path.insert(0, sys.argv[1])
import marina_worklog as wl
os.environ["MARINA_WORKLOG_SUMMARIZER"] = "   "
assert wl.summarize("p", "d") is None and "비었" in wl._LAST["fail"]
PY

# ── 6. 상태 파일로 하루 한 번 · 정책 끄기 · primary 만
rm -f "$TMP/sum.count" "$MARINA_HOME/worklog-state.json"
export MARINA_WORKLOG_SUMMARIZER="$TMP/sum-ok.sh"
tick() { python3 - "$SCRIPTS" "$@" <<'PY'
import sys
from datetime import datetime
sys.path.insert(0, sys.argv[1])
import marina_worklog as wl
y, m, d, h, primary = (int(x) for x in sys.argv[2:7])
print(wl.auto_tick(datetime(y, m, d, h, 0), primary=bool(primary)))
PY
}
r="$(tick 2026 12 6 3 1)";  case "$r" in skipped*) ;; *) fail "04시 전엔 안 돈다: $r";; esac
r="$(tick 2026 12 6 5 0)";  case "$r" in skipped*) ;; *) fail "primary 아니면 안 돈다: $r";; esac
r="$(MARINA_WORKLOG=0 tick 2026 12 6 5 1)"; case "$r" in skipped*) ;; *) fail "MARINA_WORKLOG=0 이면 안 돈다: $r";; esac
[ ! -e "$TMP/sum.count" ] || fail "건너뛴 틱이 요약기를 불렀다"
r="$(tick 2026 12 6 5 1)"
[ "$(wc -l < "$TMP/sum.count" | tr -d ' ')" = "1" ] || fail "일요일 04시 이후 첫 틱은 daily 한 번($r)"
has "$(cat "$WL/$D.md")" "FAKE-SUMMARY" "전날($D) 일지 저장"
r="$(tick 2026 12 6 9 1)"
[ "$(wc -l < "$TMP/sum.count" | tr -d ' ')" = "1" ] || fail "같은 날 두 번째 틱은 안 돈다($r)"
# 월요일 — daily(12-06: 경계 픽스처 "내일말" 이 12-06 00:00 이라 한 번) + corrections(지난 7일 한 번)
r="$(tick 2026 12 7 5 1)"
[ "$(wc -l < "$TMP/sum.count" | tr -d ' ')" = "3" ] || fail "월요일 첫 틱은 daily+corrections 두 번 더($r)"
[ -f "$WL/corrections-2026-12-07.md" ] || fail "corrections 파일 없음"
has "$(cat "$TMP/sum.in")" "또 안 했네" "지난 7일 지적이 요약기에 간다"
r="$(tick 2026 12 7 9 1)"
[ "$(wc -l < "$TMP/sum.count" | tr -d ' ')" = "3" ] || fail "월요일 두 번째 틱은 안 돈다($r)"

# ── 6b. 실패해도 그날은 다시 안 돈다(tried 를 먼저 저장) + 실패 이유가 틱 결과에 실린다
rm -f "$MARINA_HOME/worklog-state.json" "$TMP/sum.count"
printf '#!/bin/sh\necho x >> "%s/bad.count"\necho 이유가-여기 >&2\nexit 3\n' "$TMP" > "$TMP/sum-bad2.sh"; chmod +x "$TMP/sum-bad2.sh"
export MARINA_WORKLOG_SUMMARIZER="$TMP/sum-bad2.sh"
r="$(tick 2026 12 6 5 1)"
has "$r" "종료 코드 3" "요약 실패 이유(종료 코드)가 틱 결과에"
has "$r" "이유가-여기" "요약 실패 이유(stderr)가 틱 결과에"
tick 2026 12 6 6 1 >/dev/null
[ "$(wc -l < "$TMP/bad.count" | tr -d ' ')" = "1" ] || fail "실패한 날 다시 돌았다"

# ── 7. Discord 알림용 상위 줄 — TOP: 줄만 5개까지
python3 - "$SCRIPTS" <<'PY' || fail "TOP 줄"
import sys
sys.path.insert(0, sys.argv[1])
import marina_worklog as wl
text = "\n".join(["서문"] + ["TOP: %d회 · 지적%d" % (9 - i, i) for i in range(7)] + ["본문"])
top = wl.top_lines(text)
assert len(top) == 5 and top[0].startswith("9회") and all("TOP:" not in t for t in top), top
PY

echo "PASS test-worklog"
