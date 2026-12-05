#!/usr/bin/env bash
# 클로드 대화 기록 GC — `marina transcripts gc` + 데몬 틱. 보호(최근·방 sid·memory/·codex)·압축·삭제·dry-run·회수 바이트.
# 실 ~/.claude 는 절대 안 건드린다: CLAUDE_CONFIG_DIR·CODEX_HOME·MARINA_HOME 을 임시로 세운다.
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"   # MARINA_HOME 격리
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
ENTRY="$HERE/../scripts/marina-entrypoint.sh"
SCRIPTS="$HERE/../scripts"
TMP="$(mktemp -d)"; trap 'rm -rf "${TMP:?}"' EXIT
export CLAUDE_CONFIG_DIR="$TMP/claude" CODEX_HOME="$TMP/codex"
unset MARINA_TRANSCRIPT_ARCHIVE_DAYS MARINA_TRANSCRIPT_DELETE_DAYS MARINA_TRANSCRIPT_MAX_ITEMS MARINA_TRANSCRIPT_MAX_BYTES
fail() { echo "FAIL: $1"; exit 1; }
m() { bash "$ENTRY" transcripts gc "$@"; }

OLD=aaaaaaaa-0000-4000-8000-000000000001      # 40일 — 압축 대상(jsonl + 폴더)
NEW=aaaaaaaa-0000-4000-8000-000000000002      # 10일 — 보호
ROOM=aaaaaaaa-0000-4000-8000-000000000003     # 60일이지만 방 기록이 가리킴 — 보호
FORK=aaaaaaaa-0000-4000-8000-000000000004     # 60일, 방의 forkedFrom — 보호
HALF=aaaaaaaa-0000-4000-8000-000000000005     # jsonl 은 40일, 폴더 안 파일은 2일 — 보호(쓰는 중)
GZOLD=aaaaaaaa-0000-4000-8000-000000000006    # .jsonl.gz 100일 — 삭제
GZNEW=aaaaaaaa-0000-4000-8000-000000000007    # .jsonl.gz 50일 — 유지
TGOLD=aaaaaaaa-0000-4000-8000-000000000008    # .tar.gz 100일 — 삭제
P="$CLAUDE_CONFIG_DIR/projects/-proj"

setup() {
  rm -rf "${CLAUDE_CONFIG_DIR:?}" "${CODEX_HOME:?}" "${MARINA_HOME:?}"; mkdir -p "$MARINA_HOME"
  python3 - "$P" "$MARINA_HOME" "$CODEX_HOME" "$OLD" "$NEW" "$ROOM" "$FORK" "$HALF" "$GZOLD" "$GZNEW" "$TGOLD" <<'PY'
import gzip, io, json, os, sys, tarfile, time
P, H, CX, OLD, NEW, ROOM, FORK, HALF, GZOLD, GZNEW, TGOLD = sys.argv[1:]
now = time.time(); D = 86400
def age(path, days):
    t = now - days * D
    os.utime(path, (t, t))
def jl(sid, days, folder_days=None):
    os.makedirs(P, exist_ok=True)
    f = os.path.join(P, sid + ".jsonl"); open(f, "w").write('{"type":"user","text":"hello hello hello"}\n' * 400); age(f, days)
    if folder_days is not None:
        d = os.path.join(P, sid); os.makedirs(os.path.join(d, "subagents")); g = os.path.join(d, "subagents", "agent-1.jsonl")
        open(g, "w").write('{"tool":"result result result"}\n' * 400); age(g, folder_days)
        age(os.path.join(d, "subagents"), folder_days); age(d, folder_days)
jl(OLD, 40, 40); jl(NEW, 10, 10); jl(ROOM, 60, 60); jl(FORK, 60); jl(HALF, 40, 2)
os.makedirs(os.path.join(P, "memory")); mf = os.path.join(P, "memory", "MEMORY.md"); open(mf, "w").write("x" * 500); age(mf, 200); age(os.path.dirname(mf), 200)
of = os.path.join(P, "notes.txt"); open(of, "w").write("keep"); age(of, 200)
def gz(name, days):
    f = os.path.join(P, name); open(f, "wb").write(gzip.compress(b"z" * 3000)); age(f, days)
gz(GZOLD + ".jsonl.gz", 100); gz(GZNEW + ".jsonl.gz", 50)
tf = os.path.join(P, TGOLD + ".tar.gz")
with tarfile.open(tf, "w:gz") as t:
    ti = tarfile.TarInfo(TGOLD + "/a"); ti.size = 3; t.addfile(ti, io.BytesIO(b"abc"))
age(tf, 100)
os.makedirs(os.path.join(CX, "sessions"))
cf = os.path.join(CX, "sessions", "rollout-old.jsonl"); open(cf, "w").write("c" * 100); age(cf, 300)
json.dump({"sessions": [{"sessionId": ROOM, "forkedFrom": FORK, "task": "t"}, {"task": "no sid"}]}, open(os.path.join(H, "sessions.json"), "w"))
PY
}
tree_bytes() { python3 - "$CLAUDE_CONFIG_DIR/projects" <<'PY'
import os, sys
print(sum(os.lstat(os.path.join(r, f)).st_size for r, _, fs in os.walk(sys.argv[1]) for f in fs))
PY
}
snap() { (cd "$CLAUDE_CONFIG_DIR" && find . | sort | xargs stat -f '%N %z %m' 2>/dev/null; cd "$CODEX_HOME" && find . -type f | sort); }

# ── ④ dry-run: 아무것도 안 바뀐다 ──
setup; before="$(snap)"
out="$(m --dry-run --json)" || fail "dry-run 실패"
[ "$before" = "$(snap)" ] || fail "dry-run 이 파일을 바꿨다"
python3 - "$out" "$OLD" "$GZOLD" "$TGOLD" <<'PY' || fail "dry-run JSON 형태"
import json, sys
d = json.loads(sys.argv[1]); OLD, GZOLD, TGOLD = sys.argv[2:]
assert d["dryRun"] is True and d["reclaimedBytes"] == 0, d
arch = sorted(a["sid"] for a in d["archive"]); dele = sorted(a["sid"] for a in d["delete"])
assert arch == [OLD, OLD] or arch == [OLD], arch                      # jsonl + 폴더 (sid 같음)
assert len(d["archive"]) == 2 and {a["kind"] for a in d["archive"]} == {"jsonl", "dir"}, d["archive"]
assert dele == sorted([GZOLD, TGOLD]), dele
assert d["wouldFreeBytes"] > 0, d
PY
grep -q 'would' "$MARINA_HOME/transcript-gc.log" || fail "dry-run 로그 없음"
[ ! -e "$MARINA_HOME/transcript-gc-state.json" ] || fail "dry-run 이 상태를 썼다"

# ── ①②③⑤ 실제 실행 ──
setup
b0="$(tree_bytes)"
out="$(m --json)" || fail "실행 실패"
b1="$(tree_bytes)"
[ -f "$P/$OLD.jsonl.gz" ] && [ ! -e "$P/$OLD.jsonl" ] || fail "OLD jsonl 이 압축되지 않았다"
[ -f "$P/$OLD.tar.gz" ] && [ ! -e "$P/$OLD" ] || fail "OLD 폴더가 tar.gz 로 묶이지 않았다"
python3 - "$P" "$OLD" <<'PY' || fail "압축본 내용이 원본과 다르다"
import gzip, sys, tarfile
P, OLD = sys.argv[1:]
assert gzip.open(f"{P}/{OLD}.jsonl.gz").read() == ('{"type":"user","text":"hello hello hello"}\n' * 400).encode()
names = tarfile.open(f"{P}/{OLD}.tar.gz").getnames()
assert f"{OLD}/subagents/agent-1.jsonl" in names, names
PY
for keep in "$NEW.jsonl" "$NEW" "$ROOM.jsonl" "$ROOM" "$FORK.jsonl" "$HALF.jsonl" "$HALF" "memory/MEMORY.md" "notes.txt" "$GZNEW.jsonl.gz"; do
  [ -e "$P/$keep" ] || fail "보호 대상이 사라졌다: $keep"
done
[ ! -e "$P/$ROOM.jsonl.gz" ] && [ ! -e "$P/$NEW.jsonl.gz" ] && [ ! -e "$P/$HALF.jsonl.gz" ] || fail "보호 대상이 압축됐다"
[ ! -e "$P/$GZOLD.jsonl.gz" ] || fail "100일 지난 .jsonl.gz 가 안 지워졌다"
[ ! -e "$P/$TGOLD.tar.gz" ] || fail "100일 지난 .tar.gz 가 안 지워졌다"
[ -f "$CODEX_HOME/sessions/rollout-old.jsonl" ] || fail "codex 기록을 건드렸다"
python3 - "$out" "$b0" "$b1" <<'PY' || fail "회수 바이트가 실제 디스크 변화와 다르다"
import json, sys
d = json.loads(sys.argv[1]); b0, b1 = int(sys.argv[2]), int(sys.argv[3])
assert d["dryRun"] is False and d["reclaimedBytes"] > 0, d
assert d["reclaimedBytes"] == b0 - b1, (d["reclaimedBytes"], b0 - b1)
PY
grep -q 'archived' "$MARINA_HOME/transcript-gc.log" || fail "실행 로그 없음"

# ── 두 번째 실행은 할 일 없음(멱등) ──
out="$(m --json)"; python3 -c "
import json,sys; d=json.loads(sys.argv[1]); assert d['archive']==[] and d['delete']==[] and d['reclaimedBytes']==0, d" "$out" || fail "멱등이 아니다"

# ── 처리량 상한: 항목 1개 ──
setup
out="$(MARINA_TRANSCRIPT_MAX_ITEMS=1 m --json)"
python3 -c "
import json,sys; d=json.loads(sys.argv[1]); n=len(d['archive'])+len(d['delete']); assert n==1 and d['capped'] is True, d" "$out" || fail "상한 1 이 안 지켜졌다"

# ── 환경변수로 기준 바꾸기: 보관 7일이면 NEW(10일)도 대상. 하한 7 미만(3)이나 deleteDays < archiveDays 는 기본값(30·90)으로 ──
setup
out="$(MARINA_TRANSCRIPT_ARCHIVE_DAYS=7 m --dry-run --json)"
python3 -c "
import json,sys; d=json.loads(sys.argv[1]); assert '$NEW' in {a['sid'] for a in d['archive']}, d" "$out" || fail "ARCHIVE_DAYS 가 안 먹는다"
out="$(MARINA_TRANSCRIPT_ARCHIVE_DAYS=3 m --dry-run --json)"
python3 -c "
import json,sys; d=json.loads(sys.argv[1]); assert '$NEW' not in {a['sid'] for a in d['archive']} and d['policy']['archiveDays']==30, d" "$out" || fail "ARCHIVE_DAYS 하한 7 이 안 지켜진다"
out="$(MARINA_TRANSCRIPT_ARCHIVE_DAYS=40 MARINA_TRANSCRIPT_DELETE_DAYS=20 m --dry-run --json)"
python3 -c "
import json,sys; d=json.loads(sys.argv[1]); assert d['policy']['deleteDays']>=d['policy']['archiveDays'], d" "$out" || fail "deleteDays < archiveDays 를 막지 않는다"

# ── 압축 중 원본이 바뀌면(쓰는 중) 그대로 둔다 — 검증 실패 시 원본 보존 ──
setup
python3 - "$SCRIPTS" "$P" "$OLD" <<'PY' || fail "원본 변경 감지 실패"
import os, sys, time
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
P, OLD = sys.argv[2:]
f = f"{P}/{OLD}.jsonl"
orig = g._gzip_file
def racing(src, dst):
    orig(src, dst)
    with open(src, "a") as fh: fh.write("late\n")      # 압축 끝난 직후 에이전트가 이어 썼다
    t = time.time(); os.utime(src, (t, t))
g._gzip_file = racing
g.run(dry_run=False)
assert os.path.exists(f), "원본이 지워졌다"
assert not os.path.exists(f + ".gz"), "반쯤 만든 .gz 가 남았다"
PY

# ── 데몬 틱: 비-primary 는 안 돌고, 첫 실행은 예고만, 다음 주기에 실제 ──
setup
python3 - "$SCRIPTS" "$P" "$OLD" <<'PY' || fail "auto_tick 동작"
import os, sys, time
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
P, OLD = sys.argv[2:]
now = time.time()
assert g.auto_tick(0, now=now, primary=False) == "skipped:not-primary"
assert g.auto_tick(0, now=now, primary=True).startswith("armed"), "첫 실행은 예고만"
assert os.path.exists(f"{P}/{OLD}.jsonl"), "예고 단계에서 압축했다"
assert g.auto_tick(0, now=now + 60, primary=True) == "skipped:not-due"
assert g.auto_tick(0, now=now + 25 * 3600, primary=True) == "ran"
assert os.path.exists(f"{P}/{OLD}.jsonl.gz") and not os.path.exists(f"{P}/{OLD}.jsonl")
PY
# ── 덮어쓰지 않는다: 같은 sid 의 보관본이 이미 있으면 건너뛰고(failed) 원본·보관본 모두 그대로 ──
setup
python3 - "$SCRIPTS" "$P" "$OLD" "$GZOLD" <<'PY' || fail "보관본 덮어쓰기 방지"
import gzip, io, os, sys, tarfile, time
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
P, OLD, GZOLD = sys.argv[2:]
D = 86400; now = time.time()
# (b) 30일 조용하다 다시 쓴 세션 — 새 jsonl(뒷부분)이 옛 .gz(앞부분)를 덮으면 앞부분 영구 손실
old_gz = f"{P}/{OLD}.jsonl.gz"; open(old_gz, "wb").write(gzip.compress(b"FRONT-PART")); os.utime(old_gz, (now - 40 * D,) * 2)
# (a) rmtree 중간 실패로 반쯤 남은 폴더 — 온전한 tar.gz 가 이미 있다
old_tar = f"{P}/{OLD}.tar.gz"
with tarfile.open(old_tar, "w:gz") as t:
    ti = tarfile.TarInfo(OLD + "/whole"); ti.size = 5; t.addfile(ti, io.BytesIO(b"whole"))
os.utime(old_tar, (now - 100 * D,) * 2)       # 100일 — 지워질 나이이지만 같은 sid 원본(폴더·jsonl)이 남아 있다
# (c) 원본(.jsonl)이 남은 sid 의 오래된 .jsonl.gz — 같은 실행에서 delete 계획 안 함
g_gz = f"{P}/{GZOLD}.jsonl.gz"; open(f"{P}/{GZOLD}.jsonl", "w").write("late part\n"); os.utime(f"{P}/{GZOLD}.jsonl", (now - 40 * D,) * 2)
before_gz = open(old_gz, "rb").read(); before_tar = open(old_tar, "rb").read(); before_g = open(g_gz, "rb").read()
rep = g.run(dry_run=False)
assert open(old_gz, "rb").read() == before_gz, "옛 .jsonl.gz 를 덮었다"
assert open(old_tar, "rb").read() == before_tar, "온전한 .tar.gz 를 덮었거나 지웠다"
assert os.path.exists(f"{P}/{OLD}.jsonl") and os.path.isdir(f"{P}/{OLD}"), "보관 못 한 원본이 사라졌다"
assert os.path.exists(g_gz) and open(g_gz, "rb").read() == before_g, "원본이 남은 sid 의 보관본을 지웠다"
assert os.path.exists(f"{P}/{GZOLD}.jsonl"), "GZOLD 원본이 사라졌다"
assert any(f["path"].endswith(OLD + ".jsonl") for f in rep["failed"]) and any(f["path"].endswith(OLD) for f in rep["failed"]), rep["failed"]
assert not any(a["path"] in (old_gz, old_tar, g_gz) for a in rep["delete"]), rep["delete"]
assert not [n for n in os.listdir(P) if ".tmp-" in n], "임시 파일이 남았다"
PY

# ── 삭제 직전 재확인: 계획 뒤 보관본이 바뀌었으면(mtime) 지우지 않는다 ──
setup
python3 - "$SCRIPTS" "$P" "$GZOLD" <<'PY' || fail "delete 직전 재확인"
import os, sys, time
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
P, GZOLD = sys.argv[2:]
f = f"{P}/{GZOLD}.jsonl.gz"
orig = g.plan
def late(*a, **k):
    items = orig(*a, **k)
    t = time.time(); os.utime(f, (t, t))                  # 계획 뒤에 다른 일이 이 보관본을 만졌다
    return items
g.plan = late
rep = g.run(dry_run=False)
assert os.path.exists(f), "계획 뒤 바뀐 보관본을 지웠다"
assert any(x["path"] == f for x in rep["failed"]), rep["failed"]
PY

# ── --continue 방(sessionId 없음)의 기록 폴더: 그 폴더 최신 jsonl 은 보호, sessions.json 모양이 이상하면 이번엔 아무것도 안 한다 ──
setup
python3 - "$SCRIPTS" "$P" "$MARINA_HOME" "$TMP" <<'PY' || fail "방 폴더 최신 기록 보호"
import json, os, re, sys, time
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
P, H, TMP = sys.argv[2:]
D = 86400; now = time.time()
room = os.path.join(TMP, "room-wt"); os.makedirs(room)
slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(room))
proj = os.path.join(os.path.dirname(P), slug); os.makedirs(proj)
LATEST, OLDER = "bbbbbbbb-0000-4000-8000-000000000001", "bbbbbbbb-0000-4000-8000-000000000002"
for sid, days in ((LATEST, 60), (OLDER, 70)):
    f = f"{proj}/{sid}.jsonl"; open(f, "w").write("x" * 100 + "\n"); os.utime(f, (now - days * D,) * 2)
json.dump({"sessions": [{"task": "dev", "root": room}]}, open(f"{H}/sessions.json", "w"))     # sessionId 없음 = --continue
prot = g.protected_sids()
assert LATEST in prot and OLDER not in prot, prot
rep = g.run(dry_run=True)
assert [a["sid"] for a in rep["archive"] if a["sid"] in (LATEST, OLDER)] == [OLDER], rep["archive"]
# 모양 이상: dict 아님·sessions 키 없음·sessions 가 리스트 아님 → 예외(보호 목록을 모른다) → 아무것도 안 함
for bad in ([], {"x": 1}, {"sessions": {}}, "str"):
    json.dump(bad, open(f"{H}/sessions.json", "w"))
    r = g.run(dry_run=False)
    assert r["error"] and not r["archive"] and not r["delete"], (bad, r)
    assert os.path.exists(f"{P}/{os.listdir(P)[0]}")
assert os.path.exists(f"{proj}/{OLDER}.jsonl"), "이상한 sessions.json 인데 압축했다"
PY

# ── 항목 하나의 압축 오류(TarError·zlib.error)는 그 항목만 failed, 나머지는 계속 ──
setup
python3 - "$SCRIPTS" "$P" "$OLD" <<'PY' || fail "압축 오류 격리"
import os, sys, tarfile, zlib
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
P, OLD = sys.argv[2:]
real = g._archive_jsonl
def boom(src):
    raise zlib.error("Error -3 while decompressing")
g._archive_jsonl = boom
real_dir = g._archive_dir
def boom_dir(src):
    raise tarfile.ReadError("bad")
g._archive_dir = boom_dir
rep = g.run(dry_run=False)
assert len(rep["failed"]) >= 2 and rep["error"] is None, rep
assert os.path.exists(f"{P}/{OLD}.jsonl") and os.path.isdir(f"{P}/{OLD}"), "원본이 사라졌다"
assert not os.path.exists(f"{P}/aaaaaaaa-0000-4000-8000-000000000006.jsonl.gz"), "오류 뒤 delete 항목이 안 돌았다"
PY

# ── 압축 수준 6 ──
setup
python3 - "$SCRIPTS" "$P" "$OLD" <<'PY' || fail "압축 수준"
import gzip, sys, tarfile
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
P, OLD = sys.argv[2:]
seen = []
rg, rt = gzip.GzipFile, tarfile.open
class G(rg):
    def __init__(self, *a, **k): seen.append(("gz", k.get("compresslevel"))); super().__init__(*a, **k)
def T(*a, **k):
    if a[1:2] == ("w:gz",) or k.get("mode") == "w:gz": seen.append(("tar", k.get("compresslevel")))
    return rt(*a, **k)
g.gzip.GzipFile = G; g.tarfile.open = T
g.run(dry_run=False)
assert ("gz", 6) in seen and ("tar", 6) in seen, seen
PY

# ── 압축 중 죽어 남은 잔재(.<sid>.jsonl.gz.tmp-<pid>)는 하루 지나면 지운다(방금 것은 둔다) ──
setup
python3 - "$SCRIPTS" "$P" <<'PY' || fail "임시 잔재 정리"
import os, sys, time
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
P = sys.argv[2]
stale, fresh = f"{P}/.x.jsonl.gz.tmp-123", f"{P}/.y.tar.gz.tmp-456"
for f in (stale, fresh): open(f, "w").write("partial")
t = time.time() - 2 * 86400; os.utime(stale, (t, t))
g.run(dry_run=True)
assert os.path.exists(stale), "dry-run 이 잔재를 지웠다"
g.run(dry_run=False)
assert not os.path.exists(stale) and os.path.exists(fresh), (os.path.exists(stale), os.path.exists(fresh))
PY

# ── 첫 주기 dry-run 이 error 면 armedAt 을 적지 않는다(다음에도 예고부터) ──
setup
python3 - "$SCRIPTS" "$MARINA_HOME" <<'PY' || fail "armedAt 가드"
import json, os, sys, time
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
H = sys.argv[2]
json.dump([], open(f"{H}/sessions.json", "w"))
r = g.auto_tick(0, now=time.time(), primary=True)
assert not os.path.exists(g.STATE_FILE) or not g._load_state().get("armedAt"), (r, g._load_state())
PY

# ── 프로세스 간 잠금: 다른 프로세스가 쥐고 있으면 끝날 때까지 기다린다 ──
setup
python3 - "$SCRIPTS" "$MARINA_HOME" <<'PY' || fail "프로세스 간 잠금"
import subprocess, sys, time
sys.path.insert(0, sys.argv[1]); import marina_transcript_gc as g
H = sys.argv[2]
holder = subprocess.Popen([sys.executable, "-c", "import fcntl,os,sys,time\nfd=os.open(sys.argv[1],os.O_RDWR|os.O_CREAT)\nfcntl.flock(fd,fcntl.LOCK_EX)\nprint('held',flush=True)\ntime.sleep(1.5)", f"{H}/transcript-gc.lock"], stdout=subprocess.PIPE)
holder.stdout.readline()
t = time.time(); g.run(dry_run=False); waited = time.time() - t
holder.wait()
assert waited >= 1.0, f"잠금을 무시했다({waited:.2f}s)"
PY
echo "PASS test-transcript-gc"
