#!/usr/bin/env bash
# 제미나이(agy) 사용량 — `agy usage` 의 Gemini 창을 #상태 사용량 칸 한 줄과 최상위 숫자판(📊 제미나이 주간 N%)에 보인다.
# 형(2026-12-03): «우리 상태창이랑 채널에도 주간이랑 이런거 표기해줘야돼. 그래야 쓰지»
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/session_fixture.sh"
start_fake_discord
fail() { echo "FAIL: $*"; exit 1; }
export FD TMPROOT

PYTHONPATH="$DSCRIPTS:$SCRIPTS" python3 - <<'PY'
import json, os, sys, time
from pathlib import Path
import marina_gemini as mg
import marina_discord_bot as mb
import marina_discord_meters
FD = Path(os.environ["FD"])
fails = []
def check(c, m):
    if not c: fails.append(m)
def log():
    f = FD / "log.jsonl"
    return [json.loads(l) for l in f.read_text().splitlines()] if f.exists() else []

OUT = ("Gemini Models\tWeekly Limit Remaining\t73%\t2026-12-10T04:54:57Z\n"
       "Gemini Models\tFive Hour Limit Remaining\t40%\t2026-12-03T09:54:57Z\n"
       "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
       "Claude and GPT models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z\n")

# 1) 파싱 — 남은 % → 쓴 %, 5시간 먼저. Claude·GPT 줄(리셋 1970 = 안 씀)은 뺀다
ws = mg.parse_usage(OUT)
check([w["key"] for w in ws] == ["fiveHour", "weekly"], f"창 순서·종류: {ws}")
by = {w["key"]: w for w in ws}
check(by.get("weekly", {}).get("usedPercent") == 27.0 and by.get("fiveHour", {}).get("usedPercent") == 60.0, f"쓴 %: {ws}")
check(by.get("weekly", {}).get("label") == "주간" and by.get("fiveHour", {}).get("label") == "5시간", f"라벨: {ws}")
check(abs(by["weekly"]["resetsAt"] - 1796878497) < 2, f"리셋 시각(epoch): {by['weekly'].get('resetsAt')}")
check(mg.parse_usage("") == [] and mg.parse_usage("Authentication required.\n") == [], "모르는 출력이면 빈 목록")
# agy 클로드 몫(형 2026-12-08 "사용량 상태에 찍어줄거지?") — 'Claude and GPT models' 묶음, 리셋 1970(안 씀)이면 리셋 시각 없음
cw = {w["key"]: w for w in mg.parse_usage(OUT, group="Claude")}
check(cw.get("weekly", {}).get("usedPercent") == 0.0 and "resetsAt" not in cw.get("weekly", {}), f"클로드 묶음: {cw}")
OUT2 = OUT.replace("Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z",
                   "Claude and GPT models\tWeekly Limit Remaining\t98%\t2026-12-15T02:28:05Z")
cw = {w["key"]: w for w in mg.parse_usage(OUT2, group="Claude")}
check(cw["weekly"]["usedPercent"] == 2.0 and cw["weekly"].get("resetsAt"), f"클로드 주간 2%: {cw}")

# 2) agy 가 없거나 실패하면 빈 목록(#상태를 깨뜨리지 않는다), 10분 캐시
calls = []
def run_ok():
    calls.append(1); return OUT
mg._cache.clear()
check(len(mg.rate_windows(run=run_ok, wait=True)) == 2 and len(mg.rate_windows(run=run_ok, wait=True)) == 2 and len(calls) == 1, f"10분 캐시: {len(calls)}")
import subprocess
def run_timeout(): raise subprocess.TimeoutExpired("agy", 30)
mg._cache["tried"] = 0
check(len(mg.rate_windows(run=run_timeout, wait=True)) == 2, "한 번 실패해도 마지막 성공값을 유지(줄이 깜빡이지 않게)")
mg._cache["ok"] = time.time() - mg.TTL * 3 - 1; mg._cache["tried"] = 0
check(mg.rate_windows(run=run_timeout, wait=True) == [], "TTL×3 넘게 못 읽었으면 빈 목록")
mg._cache.clear()
def run_bad(): raise OSError("agy 없음")
check(mg.rate_windows(run=run_bad, wait=True) == [], "agy 없음 → 빈 목록")
# 데몬 틱을 막지 않는다 — 기본은 뒤에서 읽고 바로 돌아온다
mg._cache.clear()
def run_slow():
    time.sleep(2); return OUT
t0 = time.time(); first = mg.rate_windows(run=run_slow)
check(time.time() - t0 < 0.5 and first == [], f"뒤에서 읽기: {time.time() - t0:.2f}s {first}")
time.sleep(2.5)
check(len(mg.rate_windows(run=run_slow)) == 2, "뒤에서 읽은 값이 다음 호출에 보인다")
mg._cache.clear()

# 3) #상태 사용량 칸에 제미나이 한 줄(5시간·주간 %), 없으면 줄도 없다
snap = {"sessions": [], "usage": [{"key": "weekly", "label": "주간", "usedPercent": 6.0}], "accountUsage": {}, "loginExpiry": {},
        "geminiUsage": ws}
body = json.dumps(mb.render(snap), ensure_ascii=False)
check("제미나이 주간" in body and "27% ↻ <t:" in body and "(5시간 60% ↻ <t:" in body, f"#상태 제미나이 줄: {body[:500]}")
check("agy 클로드" not in body, "클로드 창이 없으면 그 줄 없음")
snap["agyClaudeUsage"] = mg.parse_usage(OUT2, group="Claude")
body = json.dumps(mb.render(snap), ensure_ascii=False)
check("agy 클로드 주간" in body and "2% ↻ <t:" in body and "(5시간 0%)" in body, f"#상태 agy 클로드 줄: {body[:600]}")
snap.pop("agyClaudeUsage")
mg._cache.clear()
calls = []
def run2():
    calls.append(1); return OUT2
mg.rate_windows(run=run2, wait=True)
check([w["key"] for w in mg.claude_windows(run=run2, wait=True)] == ["fiveHour", "weekly"] and len(calls) == 1,
      f"claude_windows 는 같은 agy usage 한 번을 같이 쓴다: {len(calls)}")
mg._cache.clear()
snap["geminiUsage"] = []
check("제미나이" not in json.dumps(mb.render(snap), ensure_ascii=False), "창이 없으면 제미나이 줄 없음")
# 코덱스 판엔 제미나이 줄을 안 붙인다
cs = marina_discord_meters.board_snap({"sessions": [], "usage": [], "accountUsage": {}, "loginExpiry": {}, "geminiUsage": ws, "agyClaudeUsage": ws}, codex=True)
check("agy 클로드" not in json.dumps(mb.render(cs), ensure_ascii=False), "코덱스 판엔 agy 클로드 없음")
check("제미나이" not in json.dumps(mb.render(cs), ensure_ascii=False), "코덱스 판엔 제미나이 없음")

# 4) 숫자판 — 창마다 type 4 카테고리 하나, 10분 안 재호출은 요청 0, 창 없으면 안 만든다
def creates(since): return [x for x in log()[since:] if x["m"] == "POST" and x["p"] == "/guilds/G1/channels"]
mg.rate_windows = lambda run=None: ws
n = len(log()); meters = {}
marina_discord_meters.gemini_meter_tick(meters)
names = sorted(c["b"]["name"] for c in creates(n) if c["b"].get("type") == 4)
check(len(names) == 1 and names[0].startswith("📊 제미나이 주간 27% (5시간 60% ↻"), f"제미나이 숫자판 한 칸: {names}")
n = len(log()); marina_discord_meters.gemini_meter_tick(meters)
check([x for x in log()[n:] if x["m"] in ("POST", "PATCH")] == [], "10분 안 재호출은 요청 0")
mg.rate_windows = lambda run=None: []
n = len(log()); marina_discord_meters.gemini_meter_tick({})
check(not creates(n), "창 없으면 숫자판 POST 0")

# 5) 오늘 그린 그림 장수 — gemini-image 가 남긴 기록(구독 agy · GCP 대체)을 한국 날짜로 센다(형 2026-12-03)
from datetime import datetime, timedelta, timezone
kst = timezone(timedelta(hours=9))
today = datetime.now(kst).strftime("%Y-%m-%d")
logf = Path(os.environ["MARINA_HOME"]) / "state" / "gemini-image.jsonl"
check(mg.images_today() == {"agy": 0, "gcp": 0, "gcpUsd": 0.0}, "기록 없으면 0")
logf.parent.mkdir(parents=True, exist_ok=True)
logf.write_text("\n".join([
    json.dumps({"ts": f"{today}T10:00:00+09:00", "via": "agy"}),
    json.dumps({"ts": f"{today}T11:00:00+09:00", "via": "agy"}),
    json.dumps({"ts": f"{today}T12:00:00+09:00", "via": "gcp", "model": "m", "usd": 0.07}),
    json.dumps({"ts": f"{today}T12:30:00+09:00", "via": "gcp", "model": "m"}),
    json.dumps({"ts": "2020-01-01T12:00:00+09:00", "via": "gcp"}),
    "깨진 줄"]) + "\n")
got = mg.images_today()   # 금액 없는 옛 기록은 1K 그림 값($0.067)으로 친다
check(got["agy"] == 2 and got["gcp"] == 2 and abs(got["gcpUsd"] - 0.137) < 1e-9, f"오늘 장수·금액: {got}")
snap = {"sessions": [], "usage": [], "accountUsage": {}, "loginExpiry": {}, "geminiUsage": ws, "geminiImages": {"agy": 2, "gcp": 1, "gcpUsd": 0.137}}
body = json.dumps(mb.render(snap), ensure_ascii=False)
check("그림 오늘 3장" in body and "GCP 1장" in body and "$0.14" in body and "약 200원" in body, f"#상태 그림 장수·금액: {body[:600]}")
snap["geminiImages"] = {"agy": 0, "gcp": 0}
check("그림 오늘" not in json.dumps(mb.render(snap), ensure_ascii=False), "0장이면 그림 줄 없음")
if fails:
    print("FAIL:\n  " + "\n  ".join(fails)); sys.exit(1)
PY
echo PASS test-gemini-usage
