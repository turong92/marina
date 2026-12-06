#!/usr/bin/env bash
# 원격 Compose Watch 의 멈춘 업로드가 컨테이너를 잠그면 watch 를 끊고 다시 띄운다 — 형 2026-12-06 "감지+자동 끊기".
#  - 원격(ssh) 도커에서만 켠다, MARINA_WATCH_GUARD=0 이면 끈다
#  - 연속으로 정해진 횟수만큼 잠겨야 끊는다(한 번 늦은 건 넘긴다)
#  - 끊을 때 watch 의 자손까지 죽인다 — docker 가 띄운 ssh 는 자기 프로세스 그룹이라(실측) ppid 로 따라간다
#  - 끊은 뒤 곧 또 잠기면 watch 탓이 아니다 — 다시 끊지 않는다
#  - 정지 신호(TERM)·예외에도 자손을 남기지 않는다
#  - watch 가 스스로 끝나면 그 종료 코드를 돌려준다
#  - 감시 대상 서비스 inspect 시간초과만 '잠김' — ps 지연·docker 오류·컨테이너 없음·다른 서비스는 아니다
set -euo pipefail
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)/lib/harness.sh"

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SCRIPTS="$ROOT/plugin/scripts"

PYTHONPATH="$SCRIPTS" python3 - <<'PY'
import os, shutil, signal, stat, subprocess, sys, tempfile, time, unittest
from pathlib import Path

import marina_watch_guard as g

# 299.731 = 남은 게 있으면 이 테스트 것인지 알아보는 표식(흔한 'sleep 300' 은 남의 것일 수 있다).
# 자기 세션(setsid)으로 띄운다 — docker CLI 가 띄우는 ssh 처럼 watch 의 프로세스 그룹 밖이다.
GRANDCHILD = "python3 -c 'import os,time; os.setsid(); time.sleep(299.731)'"


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def wait_dead(pid, secs=5):
    end = time.monotonic() + secs
    while time.monotonic() < end and alive(pid):
        time.sleep(0.05)
    return not alive(pid)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pids = self.tmp / "pids"
        self.logs = []
        self.addCleanup(self.reap)

    def reap(self):   # 실패해도 이 테스트가 띄운(기록한) pid 만 걷는다
        if self.pids.exists():
            for x in self.pids.read_text().split():
                try:
                    os.kill(int(x), signal.SIGKILL)
                except OSError:
                    pass

    def launched(self):
        return [int(x) for x in self.pids.read_text().split()] if self.pids.exists() else []

    def test_enabled_only_for_ssh_docker(self):
        self.assertTrue(g.enabled({"DOCKER_HOST": "ssh://win-wsl"}))
        self.assertFalse(g.enabled({}))
        self.assertFalse(g.enabled({"DOCKER_HOST": "unix:///var/run/docker.sock"}))
        self.assertFalse(g.enabled({"DOCKER_HOST": "ssh://win-wsl", "MARINA_WATCH_GUARD": "0"}))

    def test_bad_interval_env_falls_back(self):
        self.assertEqual(g._int_env({"K": "²"}, "K", 30), 30)
        self.assertEqual(g._int_env({"K": "-1"}, "K", 30), 30)
        self.assertEqual(g._int_env({"K": "5"}, "K", 30), 5)

    def test_returns_watch_exit_code(self):
        rc = g.run(["sh", "-c", "exit 7"], dict(os.environ), "p", probe_fn=lambda: True,
                   interval=0.05, misses=2, log=self.logs.append)
        self.assertEqual(rc, 7)

    def test_stall_kills_watch_and_its_out_of_group_child_then_restarts(self):
        script = f'{GRANDCHILD} & echo $! >> "{self.pids}"; wait'
        rc = g.run(["sh", "-c", script], dict(os.environ), "p", probe_fn=lambda: False,
                   interval=0.3, misses=2, cooldown=0, log=self.logs.append, max_restarts=1)
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.launched()), 2, "한 번 끊고 다시 띄웠다")
        for pid in self.launched():
            self.assertTrue(wait_dead(pid), f"그룹 밖 자손 {pid} 가 살아 있다")
        self.assertTrue(any("다시 띄운다" in m and "다시 저장" in m for m in self.logs))

    def test_single_slow_probe_is_tolerated(self):
        answers = iter([False, True] * 10)
        script = f'echo $$ >> "{self.pids}"; sleep 1; exit 3'
        rc = g.run(["sh", "-c", script], dict(os.environ), "p",
                   probe_fn=lambda: next(answers, True), interval=0.1, misses=2, log=self.logs.append)
        self.assertEqual(rc, 3)
        self.assertEqual(len(self.launched()), 1, "끊지 않았다")

    def test_still_locked_after_restart_is_not_killed_again(self):
        # 두 번째 watch 는 1.5초 뒤 스스로 끝난다 — 그 사이 계속 잠겨 있어도 다시 끊으면 안 된다
        script = (f'if [ -s "{self.pids}" ]; then echo $$ >> "{self.pids}"; sleep 1.5; exit 5; fi; '
                  f'echo $$ >> "{self.pids}"; sleep 299.731')
        rc = g.run(["sh", "-c", script], dict(os.environ), "p", probe_fn=lambda: False,
                   interval=0.1, misses=2, cooldown=600, log=self.logs.append)
        self.assertEqual(rc, 5)
        self.assertEqual(len(self.launched()), 2)
        self.assertTrue(any("끊지 않는다" in m for m in self.logs))

    def test_exception_leaves_no_children(self):
        script = f'{GRANDCHILD} & echo $! >> "{self.pids}"; wait'

        def boom():
            raise RuntimeError("probe 폭발")
        with self.assertRaises(RuntimeError):
            g.run(["sh", "-c", script], dict(os.environ), "p", probe_fn=boom, interval=0.3, misses=2,
                  log=self.logs.append)
        for pid in self.launched():
            self.assertTrue(wait_dead(pid), "예외 뒤에도 자손이 살아 있다")

    def test_sigterm_reaches_out_of_group_child(self):
        # marina.sh 정지 = 그룹 TERM. 감시자가 받아 그룹 밖 자손(ssh 자리)에 전해야 한다
        script = f'{GRANDCHILD} & echo $! >> "{self.pids}"; wait'
        runner = subprocess.Popen([sys.executable, "-c",
            "import os, sys, marina_watch_guard as g\n"
            f"sys.exit(g.run(['sh', '-c', {script!r}], dict(os.environ), 'p', probe_fn=lambda: True, interval=0.2))"],
            env={**os.environ, "PYTHONPATH": os.environ.get("PYTHONPATH", "")})
        end = time.monotonic() + 5
        while time.monotonic() < end and not self.launched():
            time.sleep(0.05)
        self.assertTrue(self.launched(), "자손이 안 떴다")
        time.sleep(0.2)
        runner.send_signal(signal.SIGTERM)
        self.assertEqual(runner.wait(timeout=5), 143)
        for pid in self.launched():
            self.assertTrue(wait_dead(pid), "정지 뒤에도 그룹 밖 자손이 살아 있다")


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()

    def fake_docker(self, ps_out, inspect_sleep=0, ps_rc=0, ps_sleep=0, slow_id=""):
        # slow_id 가 비면 inspect 는 늘 늦고, 주면 그 id 가 인자에 있을 때만 늦는다
        slow = f'sleep {inspect_sleep}' if not slow_id else \
            f'case " $* " in *" {slow_id} "*) sleep {inspect_sleep};; esac'
        f = self.bin / "docker"
        f.write_text(
            "#!/bin/sh\n"
            f'if [ "$1" = ps ]; then sleep {ps_sleep}; printf "{ps_out}"; exit {ps_rc}; fi\n'
            'if [ "$1" = inspect ]; then\n'
            f'  {slow}\n'
            '  echo running; exit 0\nfi\n'
            "exit 1\n")
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
        return {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "MARINA_SSH_MUX": "0"}

    def test_hung_inspect_is_stalled(self):
        env = self.fake_docker("abc web\\n", inspect_sleep=30)
        t = time.monotonic()
        self.assertFalse(g.probe("p", env, ["web"], timeout=1))
        self.assertLess(time.monotonic() - t, 5, "시간초과 뒤 바로 돌아온다")

    def test_quick_inspect_is_responsive(self):
        self.assertTrue(g.probe("p", self.fake_docker("abc web\\n"), ["web"], timeout=5))

    def test_other_service_lock_is_ignored(self):
        env = self.fake_docker("abc web\\ndef db\\n", inspect_sleep=30, slow_id="def")
        self.assertTrue(g.probe("p", env, ["web"], timeout=1), "감시 안 하는 db 가 잠겨도 watch 는 안 끊는다")
        self.assertFalse(g.probe("p", env, ["db"], timeout=1))

    def test_slow_ps_or_docker_error_or_no_containers_is_not_stalled(self):
        self.assertTrue(g.probe("p", self.fake_docker("abc web\\n", ps_sleep=30), ["web"], ps_timeout=1))
        self.assertTrue(g.probe("p", self.fake_docker(""), ["web"], timeout=5))
        self.assertTrue(g.probe("p", self.fake_docker("", ps_rc=1), ["web"], timeout=5))

    def test_missing_docker_is_not_stalled(self):
        env = {**os.environ, "PATH": str(self.bin), "MARINA_SSH_MUX": "0"}
        self.assertTrue(g.probe("p", env, ["web"], timeout=1))


if __name__ == "__main__":
    unittest.main(verbosity=1)
PY
echo "PASS test-watch-guard"
