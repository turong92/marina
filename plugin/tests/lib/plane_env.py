"""Plane 시험 공용 — 가짜 Plane+격리 홈(Env)·check. test-plane.sh 의 sync·comments 섹션이 쓴다."""
import json, os, sys, tempfile, time
from pathlib import Path
import marina_plane as mp
import marina_plane_sync as ps
from fake_plane import FakePlane

fails = []
def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)

ps._tmux_alive = lambda rec: True      # 방은 기본으로 켜져 있다 — 시험이 필요하면 다시 덮는다(실 tmux 를 안 부른다)
ROOT = Path(os.environ["MARINA_HOME"])
T0 = 1_800_000_000


class Env:
    def __init__(self, projects=("MAR", "OVA"), run_setup=True):
        d = Path(tempfile.mkdtemp(prefix="sync-", dir=str(ROOT)))
        self.home = d / "home"; self.home.mkdir()
        self.fp = FakePlane.start(d / "fake", projects=list(projects))
        self.client = mp.Client(self.fp.base, "sumin", self.fp.key)
        (self.home / "plane.json").write_text(json.dumps({
            "enabled": True, "baseUrl": self.fp.base, "workspace": "sumin",
            "projects": {"marina": "MAR", "ovation": "OVA"}}))
        self.recs = []
        self.d = d
        if run_setup:
            ps.setup(self.home, self.client)

    def room(self, task, project="marina", created=T0 - 100, **files):
        sd = self.d / "sd" / (project + "-" + task); sd.mkdir(parents=True, exist_ok=True)
        for k, v in files.items():
            (sd / k).write_text(v)
        rec = {"project": project, "task": task, "stateDir": str(sd), "createdAt": created, "title": "제목 " + task}
        self.recs.append(rec); self.save()
        return rec

    def save(self):
        (self.home / "sessions.json").write_text(json.dumps({"sessions": self.recs}))

    def sync(self, now, **kw):
        return ps.sync_once(self.home, self.client, now, **kw)

    def cfg(self, **extra):
        c = json.loads((self.home / "plane.json").read_text()); c.update(extra)
        (self.home / "plane.json").write_text(json.dumps(c))

    def event(self, frm, to, body, how="delivered", raw=None):
        with open(str(self.home / "room-events.jsonl"), "a", encoding="utf-8") as f:
            f.write((raw if raw is not None else json.dumps({"ts": 1.0, "type": "room-send", "from": frm, "to": to,
                                                             "body": body, "how": how}, ensure_ascii=False)) + "\n")

    def comments_of(self, rec_ext):
        iid = self.state()["links"][rec_ext]["issueId"]
        return [c["comment_html"] for c in self.fp.comments() if c["issue"] == iid]

    def state(self):
        return json.loads((self.home / "plane" / "state.json").read_text())

    def writes(self):
        return [r for r in self.fp.log() if r["method"] in ("POST", "PATCH")]

    def stop(self):
        self.fp.stop()


def pid_of(e, ident):
    return next(p["id"] for p in e.client.projects() if p["identifier"] == ident)

def state_names(e, pid):
    return {s["id"]: s["name"] for s in e.fp.states(pid)}

def issue_state_name(e, iid):
    iss = e.fp.issues()[iid]
    return state_names(e, iss["project"])[iss["state"]]


