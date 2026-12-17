#!/usr/bin/env python3
"""테스트용 가짜 Plane v1.5.2 REST — marina_plane 이 쓰는 호출만(프로젝트·상태·일감·댓글·연결).
테스트(파이썬)에서: `from fake_plane import FakePlane` (PYTHONPATH 에 tests/lib)
    fp = FakePlane.start(tmpdir, projects=["MAR"])   # 별도 프로세스로 뜬다. fp.base · fp.key
    fp.issues() / fp.comments() / fp.relations() / fp.states(pid)   # 서버 안의 현재 값
    fp.log() / fp.clear_log()      # 받은 요청 [{method,path,query,headers(소문자 키),body}] — 관리용(/_fake/) 호출은 안 남는다
    fp.mode("503"|"429"|"400"|"reject"|"delay:1.5"|"off", after=0)   # 장애 주입. after=N 이면 앞으로 N 번은 정상, 그 뒤부터 실패
    fp.config(page_size=2)         # 커서 페이지 크기(기본 100)
    fp.set_issue_group(iid, "completed")   # 형이 Plane 에서 일감을 옮긴 것 흉내(그 그룹 첫 상태로)
    fp.add_project("OVA") / fp.stop()
직접 띄우기: python3 fake_plane.py <dir> [MAR,OVA] → <dir>/port 에 포트.
- 인증은 X-API-Key == fp.key(없거나 다르면 401). 기본 상태 4개(Todo·In Progress·Done·Cancelled)가 프로젝트마다 있다.
- 장애 모드: 503·429 는 그 코드로, 400 은 받은 키를 본문에 되돌려 준다(오류 메시지가 키를 가리는지 보려고),
  reject 는 응답 없이 연결을 끊고, delay:S 는 S 초 뒤에 정상 응답한다.
- 일감 만들기: 같은 external_source+external_id 면 409 {"error","id"}(Plane 과 같다). GET ?external_id=&external_source= 는 한 건.
- 일감 목록·프로젝트·상태는 {"results":[…],"next_cursor","next_page_results"} 로 커서 페이지(cursor 는 오프셋 문자열)."""
import json
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

KEY = "plane_api_fakekey0123456789"
DEFAULT_STATES = [("Todo", "unstarted"), ("In Progress", "started"), ("Done", "completed"), ("Cancelled", "cancelled")]


class Store:
    def __init__(self, key):
        self.key = key
        self.lock = threading.Lock()
        self.n = 0
        self.projects = {}   # pid -> {"id","identifier","name"}
        self.states = {}     # pid -> [state]
        self.issues = {}     # iid -> issue (+ "project")
        self.comments = []
        self.relations = []
        self.log = []
        self.page_size = 100
        self.mode = "off"
        self.after = 0

    def uid(self, kind):
        self.n += 1
        return "%s-%04d" % (kind, self.n)

    def add_project(self, ident):
        pid = self.uid("prj")
        self.projects[pid] = {"id": pid, "identifier": ident, "name": ident}
        self.states[pid] = [self.new_state(pid, n, g) for n, g in DEFAULT_STATES]
        return pid

    def new_state(self, pid, name, group, color="#6B7280"):
        return {"id": self.uid("st"), "name": name, "group": group, "color": color, "project": pid}


def make_handler(store):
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

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            try:
                return json.loads(raw) if raw else {}
            except ValueError:
                return {}

        def _route(self, method):
            u = urlsplit(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            body = self._body() if method in ("POST", "PATCH", "PUT") else {}
            parts = [p for p in u.path.split("/") if p]
            if parts and parts[0] == "_fake":
                return self._admin(method, parts[1:], q, body)
            with store.lock:
                store.log.append({"method": method, "path": u.path, "query": q, "body": body,
                                  "headers": {k.lower(): v for k, v in self.headers.items()}})
                mode = store.mode
                if store.after > 0:
                    store.after -= 1
                    mode = "off"
            if mode == "reject":
                self.close_connection = True
                self.connection.close()
                return
            if mode.startswith("delay:"):
                time.sleep(float(mode.split(":", 1)[1]))
            elif mode in ("503", "429"):
                return self._send(int(mode), {"error": "injected"})
            elif mode == "400":
                return self._send(400, {"error": "bad request", "echo": self.headers.get("X-API-Key", "")})
            if self.headers.get("X-API-Key") != store.key:
                return self._send(401, {"detail": "Authentication credentials were not provided."})
            with store.lock:
                return self._api(method, parts, q, body)

        def _page(self, items, q):
            size = store.page_size
            if q.get("per_page"):
                size = min(size, int(q["per_page"]))
            start = int(q.get("cursor") or 0)
            chunk = items[start:start + size]
            more = start + size < len(items)
            self._send(200, {"results": chunk, "next_cursor": str(start + size), "next_page_results": more,
                             "prev_cursor": "", "prev_page_results": start > 0,
                             "count": len(chunk), "total_results": len(items)})

        def _api(self, method, parts, q, body):
            # api v1 workspaces {ws} projects [pid [states [sid] | work-items [iid [comments|relations]]]]
            if parts[:3] != ["api", "v1", "workspaces"] or len(parts) < 5 or parts[4] != "projects":
                return self._send(404, {"error": "not found"})
            rest = parts[5:]
            if not rest:
                if method == "GET":
                    return self._page(list(store.projects.values()), q)
                return self._send(405)
            pid = rest[0]
            if pid not in store.projects:
                return self._send(404, {"error": "project not found"})
            sub = rest[1:]
            if sub[:1] == ["states"]:
                if len(sub) == 1 and method == "GET":
                    return self._page(store.states[pid], q)
                if len(sub) == 1 and method == "POST":
                    if not body.get("name") or not body.get("color"):
                        return self._send(400, {"error": "name and color required"})
                    st = store.new_state(pid, body["name"], body.get("group", "backlog"), body["color"])
                    store.states[pid].append(st)
                    return self._send(201, st)
                if len(sub) == 2 and method == "PATCH":
                    st = next((s for s in store.states[pid] if s["id"] == sub[1]), None)
                    if not st:
                        return self._send(404, {"error": "state not found"})
                    st.update({k: v for k, v in body.items() if k in ("name", "color", "group")})
                    return self._send(200, st)
                return self._send(405)
            if sub[:1] == ["work-items"]:
                return self._items(method, pid, sub[1:], q, body)
            self._send(404, {"error": "not found"})

        def _items(self, method, pid, sub, q, body):
            items = [i for i in store.issues.values() if i["project"] == pid]
            if not sub:
                if method == "GET":
                    if q.get("external_id") and q.get("external_source"):
                        hit = next((i for i in items if i["external_id"] == q["external_id"]
                                    and i["external_source"] == q["external_source"]), None)
                        return self._send(200, hit) if hit else self._send(404, {"error": "not found"})
                    return self._page(items, q)
                if method == "POST":
                    if not body.get("name"):
                        return self._send(400, {"name": ["This field is required."]})
                    ext, src = body.get("external_id"), body.get("external_source")
                    if ext and src:
                        dup = next((i for i in items if i["external_id"] == ext and i["external_source"] == src), None)
                        if dup:
                            return self._send(409, {"error": "Issue with the same external id and external source already exists",
                                                    "id": dup["id"]})
                    iid = store.uid("iss")
                    seq = len(items) + 1
                    state = body.get("state") or next(s["id"] for s in store.states[pid] if s["group"] == "unstarted")
                    issue = {"id": iid, "project": pid, "name": body["name"], "description_html": body.get("description_html", ""),
                             "state": state, "external_id": ext, "external_source": src, "sequence_id": seq,
                             "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                    store.issues[iid] = issue
                    return self._send(201, issue)
                return self._send(405)
            iid = sub[0]
            issue = store.issues.get(iid)
            if not issue or issue["project"] != pid:
                return self._send(404, {"error": "work item not found"})
            if len(sub) == 1:
                if method == "GET":
                    return self._send(200, issue)
                if method == "PATCH":
                    issue.update({k: v for k, v in body.items() if k in ("name", "description_html", "state")})
                    issue["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    return self._send(200, issue)
                return self._send(405)
            if sub[1] == "comments" and method == "POST":
                if not body.get("comment_html"):
                    return self._send(400, {"comment_html": ["required"]})
                c = {"id": store.uid("cmt"), "issue": iid, "project": pid, "comment_html": body["comment_html"]}
                store.comments.append(c)
                return self._send(201, c)
            if sub[1] == "relations" and method == "POST":
                if not body.get("relation_type") or not body.get("issues"):
                    return self._send(400, {"error": "relation_type and issues required"})
                for other in body["issues"]:
                    store.relations.append({"issue": iid, "related_issue": other, "relation_type": body["relation_type"]})
                return self._send(201, {"message": "ok"})
            self._send(404, {"error": "not found"})

        def _admin(self, method, parts, q, body):
            with store.lock:
                name = parts[0] if parts else ""
                if name == "log":
                    return self._send(200, store.log)
                if name == "clear-log":
                    store.log = []
                    return self._send(200, {})
                if name == "mode":
                    store.mode, store.after = body.get("mode", "off"), int(body.get("after", 0))
                    return self._send(200, {})
                if name == "config":
                    store.page_size = int(body.get("page_size", store.page_size))
                    return self._send(200, {})
                if name == "project":
                    return self._send(200, {"id": store.add_project(body["identifier"])})
                if name == "issues":
                    return self._send(200, store.issues)
                if name == "comments":
                    return self._send(200, store.comments)
                if name == "relations":
                    return self._send(200, store.relations)
                if name == "states":
                    return self._send(200, store.states.get(q.get("pid"), []))
                if name == "set-issue-group":
                    issue = store.issues[body["id"]]
                    issue["state"] = next(s["id"] for s in store.states[issue["project"]] if s["group"] == body["group"])
                    return self._send(200, issue)
            self._send(404, {"error": "unknown admin call"})

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_PATCH(self):
            self._route("PATCH")

        def do_PUT(self):
            self._route("PUT")

        def do_DELETE(self):
            self._route("DELETE")
    return H


def serve(state_dir, projects):
    state_dir.mkdir(parents=True, exist_ok=True)
    store = Store(KEY)
    for ident in projects:
        store.add_project(ident)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store))
    srv.daemon_threads = True
    (state_dir / "port").write_text(str(srv.server_address[1]))
    srv.serve_forever()


class FakePlane:
    """테스트용 핸들 — 서버는 별도 프로세스, 관리 호출은 /_fake/."""
    key = KEY

    def __init__(self, proc, port):
        self.proc, self.base = proc, "http://127.0.0.1:%d" % port

    @classmethod
    def start(cls, state_dir, projects=("MAR",)):
        state_dir = Path(state_dir)
        state_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen([sys.executable, __file__, str(state_dir), ",".join(projects)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = state_dir / "port"
        for _ in range(100):
            if port_file.exists() and port_file.read_text().strip():
                return cls(proc, int(port_file.read_text()))
            time.sleep(0.05)
        proc.kill()
        raise RuntimeError("fake_plane 이 안 떴다")

    def _call(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + "/_fake/" + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"null")

    def log(self):
        return self._call("GET", "log")

    def clear_log(self):
        self._call("POST", "clear-log", {})

    def mode(self, mode, after=0):
        self._call("POST", "mode", {"mode": mode, "after": after})

    def config(self, page_size=None):
        self._call("POST", "config", {"page_size": page_size} if page_size else {})

    def add_project(self, ident):
        return self._call("POST", "project", {"identifier": ident})["id"]

    def issues(self):
        return self._call("GET", "issues")

    def comments(self):
        return self._call("GET", "comments")

    def relations(self):
        return self._call("GET", "relations")

    def states(self, pid):
        return self._call("GET", "states?pid=" + pid)

    def set_issue_group(self, iid, group):
        return self._call("POST", "set-issue-group", {"id": iid, "group": group})

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


if __name__ == "__main__":
    serve(Path(sys.argv[1]), [p for p in (sys.argv[2] if len(sys.argv) > 2 else "").split(",") if p])
