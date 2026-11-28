"""UX16 E·F1 — 테스트 뒤 게임 유지(keep_game), 같은 실행 파일의 낯선 프로세스 알리기.

실제 daemon + 실제 runner(Windows 플랫폼) + 게임 대신 파이썬 (UX13 검사와 같은 대역 — 창이 없어
게임 실행 노드는 `timeout`으로 나가지만 프로세스는 떠 있다).

- E1: `keep_game` 실행이 끝나도 실행이 띄운 게임이 살아 있고, 부른 주체의 `@game`·띄운 게임
  기억(같은 게임 하나만 규칙의 대상)이 된다 — 같은 주체의 `app.launch`가 그 게임을 끄고 띄운다.
  false면 지금처럼 실행 Job과 함께 끝난다. 그래프의 게임 종료 노드는 그대로 끈다.
- F1: 시작 때 이미 떠 있는 낯선 같은 실행 파일 프로세스는 결과 경고(끄지 않음), 실행 중 새로 뜬
  것은 `foreign_game_process` 이벤트.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from helpers.graphs import GraphBuilder

from kb_testing.daemon import ThreadDaemon
from kb_testing.proc import wait_until
from kb_testing.sample_game import copy_example_workspace
from kookabug_core.permissions import Principal

pytestmark = [
    pytest.mark.process,
    pytest.mark.timeout(300),
    pytest.mark.skipif(sys.platform != "win32", reason="Windows Job·프로세스"),
]

AGENT = {"kind": "agent", "name": "mcp", "version": "0", "id": "agent-ux16", "attended": False}
GRAPH = "tests/ux16_keep.graph.json"
CLOSE_GRAPH = "tests/ux16_keep_close.graph.json"
SLOW_GRAPH = "tests/ux16_slow.graph.json"
PYTHON: str = getattr(sys, "_base_executable", "") or sys.executable
WAIT_MS = 1500


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
    root = copy_example_workspace(tmp_path)
    pids = tmp_path / "game.pids"
    code = (
        "import os, sys, time; f = open(sys.argv[1], 'a'); f.write(f'{os.getpid()}\\n'); "
        "f.close(); time.sleep(120)"
    )
    local = root / ".kookabug" / "local.json"
    body = json.loads(local.read_text("utf-8"))
    body["permissions"] = {"preset": "full"}
    body["settings"] = {"game.executable": PYTHON, "game.args": ["-c", code, str(pids)]}
    local.write_text(json.dumps(body), encoding="utf-8")
    launch = {"timeout_ms": WAIT_MS}
    (
        GraphBuilder()
        .entry("n_launch")
        .node(
            "n_launch",
            "core.app.launch",
            inputs=launch,
            next={"attached": "n_pass", "timeout": "n_pass"},
        )
        .node("n_pass", "core.test.pass")
        .write(root, GRAPH)
    )
    (
        GraphBuilder()
        .entry("n_launch")
        .node(
            "n_launch",
            "core.app.launch",
            inputs=launch,
            next={"attached": "n_close", "timeout": "n_close"},
        )
        .node(
            "n_close",
            "core.app.close",
            inputs={"process": {"$link": "n_launch.process"}},
            next={"closed": "n_pass", "timeout": "n_pass"},
        )
        .node("n_pass", "core.test.pass")
        .write(root, CLOSE_GRAPH)
    )
    (
        GraphBuilder()
        .entry("n_wait")
        .node("n_wait", "core.flow.delay", inputs={"ms": 8000}, next={"done": "n_pass"})
        .node("n_pass", "core.test.pass")
        .write(root, SLOW_GRAPH)
    )
    return root, pids


def _pids(path: Path) -> list[int]:
    if not path.exists():
        return []
    return [int(line) for line in path.read_text("utf-8").split()]


def alive(pid: int) -> bool:
    from kookabug_core.win.process import Process

    try:
        with Process.open(pid) as proc:
            return proc.alive()
    except ProcessLookupError:
        return False


@contextlib.contextmanager
def _cleanup(pids: Path) -> Iterator[list[int]]:
    extra: list[int] = []
    try:
        yield extra
    finally:
        for pid in [*_pids(pids), *extra]:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)


def _events(started: dict[str, Any]) -> list[dict[str, Any]]:
    path = Path(started["run_dir"]) / "events.jsonl"
    if not path.exists():
        return []  # runner가 아직 기록을 열지 않았다
    lines = path.read_text("utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _end(client: Any, run_id: str) -> dict[str, Any]:
    status = client.call(
        "run.status", {"run_id": run_id, "wait_ms": 120000, "until": "end"}, timeout=180
    )
    assert status["state"] == "ended", status
    return status


def test_keep_game_survives_and_becomes_callers_game(tmp_path: Path) -> None:
    root, pids = _workspace(tmp_path)
    principal = Principal("agent", AGENT["id"], attended=False)
    with _cleanup(pids), ThreadDaemon(root) as d, d.client(AGENT) as agent:
        started = agent.call(
            "run.start", {"path": GRAPH, "idempotency_key": "k1", "keep_game": True}
        )
        status = _end(agent, started["run_id"])
        assert status["outcome"]["verdict"] == "pass"
        [game] = _pids(pids)
        assert alive(game)  # 실행 Job과 함께 끝나지 않았다
        kept = [e for e in _events(started) if e.get("event") == "game.kept"]
        assert [e["pid"] for e in kept] == [game] and kept[0]["executable"] == PYTHON
        # 부른 주체의 @game·띄운 게임 기억
        ref = d.daemon.game.get(principal)
        assert ref is not None and ref.pid == game
        owners = {owner: g.pid for owner, g in d.daemon.run_manager.launched.items()}
        assert owners.get(f"agent:{AGENT['id']}") == game
        # 같은 게임 하나만 규칙의 대상: 같은 주체가 다시 띄우면 그 게임을 끄고 띄운다
        again = agent.call("app.launch", {}, timeout=120)
        assert again["replaced_pid"] == game
        wait_until(lambda: not alive(game), timeout=30)


def test_without_keep_game_run_cleans_up(tmp_path: Path) -> None:
    root, pids = _workspace(tmp_path)
    with _cleanup(pids), ThreadDaemon(root) as d, d.client(AGENT) as agent:
        started = agent.call("run.start", {"path": GRAPH, "idempotency_key": "k1"})
        _end(agent, started["run_id"])
        [game] = _pids(pids)
        wait_until(lambda: not alive(game), timeout=30)
        assert not [e for e in _events(started) if e.get("event") == "game.kept"]
        assert f"agent:{AGENT['id']}" not in dict(d.daemon.run_manager.launched.items())


def test_keep_game_still_runs_close_node(tmp_path: Path) -> None:
    root, pids = _workspace(tmp_path)
    with _cleanup(pids), ThreadDaemon(root) as d, d.client(AGENT) as agent:
        started = agent.call(
            "run.start", {"path": CLOSE_GRAPH, "idempotency_key": "k1", "keep_game": True}
        )
        _end(agent, started["run_id"])
        [game] = _pids(pids)
        wait_until(lambda: not alive(game), timeout=30)  # 게임 종료 노드는 테스트의 뜻
        assert f"agent:{AGENT['id']}" not in dict(d.daemon.run_manager.launched.items())


def test_foreign_same_executable_warned_and_recorded(tmp_path: Path) -> None:
    root, pids = _workspace(tmp_path)
    with _cleanup(pids) as extra, ThreadDaemon(root) as d, d.client(AGENT) as agent:
        before = subprocess.Popen([PYTHON, "-c", "import time; time.sleep(120)"])
        extra.append(before.pid)
        started = agent.call("run.start", {"path": SLOW_GRAPH, "idempotency_key": "k1"})
        assert before.pid in started["foreign_game_pids"]  # 거부하지 않고 알리기만
        # 실행 중(첫 스텝이 시작된 뒤) 같은 실행 파일이 새로 뜬다 (다른 작업·사람)
        wait_until(
            lambda: any(e.get("event") == "step.start" for e in _events(started)), timeout=60
        )
        later = subprocess.Popen([PYTHON, "-c", "import time; time.sleep(120)"])
        extra.append(later.pid)
        status = _end(agent, started["run_id"])
        events = [e for e in _events(started) if e.get("event") == "foreign_game_process"]
        assert later.pid in [e["pid"] for e in events]
        assert before.pid not in [e["pid"] for e in events]
        assert any("바깥 원인" in a for a in status["progress"]["attention"])
        assert alive(before.pid) and alive(later.pid)  # 끄지 않는다
        launched = agent.call("app.launch", {}, timeout=120)
        assert before.pid in launched["foreign_game_pids"]


def test_keep_game_two_launches_stops_earlier_game(tmp_path: Path) -> None:
    """UX16 검수 1 Mid: keep_game 실행이 게임 실행 노드를 두 번 지나면(창이 늦어 timeout → 다시
    띄우기) 넘기지 않는 앞 게임은 실행 끝에 꺼지고, 넘긴 마지막 게임만 살아 있다 — 아무도 기억하지
    않는 고아가 남지 않는다."""
    root, pids = _workspace(tmp_path)
    launch = {"timeout_ms": WAIT_MS}
    (
        GraphBuilder()
        .entry("n_launch1")
        .node(
            "n_launch1",
            "core.app.launch",
            inputs=launch,
            next={"attached": "n_launch2", "timeout": "n_launch2"},
        )
        .node(
            "n_launch2",
            "core.app.launch",
            inputs=launch,
            next={"attached": "n_pass", "timeout": "n_pass"},
        )
        .node("n_pass", "core.test.pass")
        .write(root, "tests/ux16_twice.graph.json")
    )
    with _cleanup(pids), ThreadDaemon(root) as d, d.client(AGENT) as agent:
        started = agent.call(
            "run.start",
            {"path": "tests/ux16_twice.graph.json", "idempotency_key": "k1", "keep_game": True},
        )
        _end(agent, started["run_id"])
        first, second = _pids(pids)
        kept = [e["pid"] for e in _events(started) if e.get("event") == "game.kept"]
        assert kept == [first, second]
        wait_until(lambda: not alive(first), timeout=30)  # 넘기지 않는 앞 게임은 끈다
        assert alive(second)
        owners = {owner: g.pid for owner, g in d.daemon.run_manager.launched.items()}
        assert owners == {f"agent:{AGENT['id']}": second}
        # 같은 주체가 다시 띄우면 넘긴 게임만 끄고 띄운다 — 같은 게임 둘이 남지 않는다
        again = agent.call("app.launch", {}, timeout=120)
        assert again["replaced_pid"] == second
        assert first not in (again.get("foreign_game_pids") or [])
        wait_until(lambda: not alive(second), timeout=30)


TK_GAME = (
    "import os, sys, tkinter; f = open(sys.argv[1], 'a'); f.write(f'{os.getpid()}\\n'); "
    "f.close(); r = tkinter.Tk(); r.title('ux16-gone'); r.geometry('320x240'); "
    "t = lambda: r.destroy() if os.path.exists(sys.argv[2]) else r.after(200, t); "
    "r.after(200, t); r.after(90000, r.destroy); r.mainloop()"
)
"""창 하나를 띄운 게임 대역. 신호 파일(argv[2])이 생기면 창을 닫고 끝난다 (최대 90초)."""


def test_window_gone_reason_names_foreign_process(tmp_path: Path) -> None:
    """UX16 F1 (검수 1 Low): 실행 중 같은 실행 파일의 낯선 프로세스가 뜬 뒤 게임 창이 닫혀
    `window_gone`으로 끝나면 이유에 그 PID와 "바깥 원인일 수 있음"이 붙는다."""
    root, pids = _workspace(tmp_path)
    local = root / ".kookabug" / "local.json"
    body = json.loads(local.read_text("utf-8"))
    close = tmp_path / "close.signal"
    body["settings"] = {
        "game.executable": PYTHON,
        "game.args": ["-c", TK_GAME, str(pids), str(close)],
    }
    local.write_text(json.dumps(body), encoding="utf-8")
    (
        GraphBuilder()
        .entry("n_launch")
        .node(
            "n_launch",
            "core.app.launch",
            inputs={"timeout_ms": 20000},
            next={"attached": "n_watch", "timeout": "n_pass"},
        )
        .node(
            "n_watch",
            "core.screen.wait_stable",
            inputs={"stable_ms": 60000, "timeout_ms": 60000},
            next={"stable": "n_pass", "timeout": "n_pass"},
        )
        .node("n_pass", "core.test.pass")
        .write(root, "tests/ux16_gone.graph.json")
    )
    with _cleanup(pids) as extra, ThreadDaemon(root) as d, d.client(AGENT) as agent:
        started = agent.call(
            "run.start", {"path": "tests/ux16_gone.graph.json", "idempotency_key": "k1"}
        )
        wait_until(
            lambda: any(
                e.get("event") == "step.start" and e.get("node") == "n_watch"
                for e in _events(started)
            ),
            timeout=60,
        )
        later = subprocess.Popen([PYTHON, "-c", "import time; time.sleep(120)"])
        extra.append(later.pid)
        # 감시(3초마다)가 낯선 프로세스를 알아본 뒤에 게임 창을 닫는다
        wait_until(
            lambda: any(
                (e.get("event") == "foreign_game_process" and e.get("pid") == later.pid)
                or e.get("event") == "run.end"
                for e in _events(started)
            ),
            timeout=60,
        )
        early = [e for e in _events(started) if e.get("event") == "run.end"]
        if early and str(early[0].get("code")).startswith("capture"):
            # 실제 창 캡처가 안 되는 환경(포그라운드 없는 세션 등) — 이유 문구는 runner 단위
            # 검사(`tests/runner/test_ux16_window_gone_reason.py`)가 본다
            pytest.skip(f"실제 창 캡처 안 됨: {early[0].get('code')}")
        close.write_text("", encoding="utf-8")
        status = _end(agent, started["run_id"])
        events = _events(started)
        [end] = [e for e in events if e.get("event") == "run.end"]
        assert end["code"] == "window_gone", end
        assert f"PID {later.pid}" in end["reason"] and "바깥 원인일 수 있음" in end["reason"]
        assert status["outcome"]["verdict"] != "pass"
