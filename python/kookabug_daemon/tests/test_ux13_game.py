"""UX13 B — 같은 게임은 하나만. 실제 daemon + 실제 runner(Windows 플랫폼) + 게임 대신 파이썬.

- B1: 사람이 앱에서 띄운 게임이 떠 있는 채 그래프 실행(서브그래프 안 `core.app.launch`)이 같은
  게임을 띄우면 사람 게임을 끝내고 하나만 남는다(실행 기록에 남김). Kookabug이 기억하지 않는 같은
  실행 파일의 프로세스는 그대로다. 다른 작업이 쓰는 게임이면 `game_in_use`로 멈추고 아무것도 끄지
  않는다.
- B2: `allow_multiple`이면 둘 다 남는다.
- B3: 실행이 끝나면 실행이 (서브그래프에서) 띄운 게임도 끝난다(실행 Job).
- daemon `app.launch`: 다른 Agent가 띄운 같은 게임도 끄고 띄운다, 탐색 중인 Agent의 게임이면
  `game_in_use`.

게임 프로세스는 창이 없다 — 게임 실행 노드는 `timeout`으로 나가지만 프로세스는 이미 떠 있다.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from helpers.graphs import GraphBuilder, subgraph_interface

from kb_testing.daemon import ThreadDaemon
from kb_testing.proc import wait_until
from kb_testing.sample_game import copy_example_workspace
from kookabug_daemon.client import DaemonError

pytestmark = [
    pytest.mark.process,
    pytest.mark.timeout(300),
    pytest.mark.skipif(sys.platform != "win32", reason="Windows Job·프로세스"),
]

AGENT = {"kind": "agent", "name": "mcp", "version": "0", "id": "agent-ux13", "attended": False}
OTHER = {**AGENT, "id": "agent-ux13-other"}
SUB = "subgraphs/common/ux13_launch.graph.json"
GRAPH = "tests/ux13_launch.graph.json"
PYTHON: str = getattr(sys, "_base_executable", "") or sys.executable
"""게임 대역 실행 파일. venv의 python.exe는 실제 인터프리터를 자식으로 띄워 PID가 달라진다."""
WAIT_MS = 8000
"""게임 실행 노드가 창을 기다리는 시간 — 그 사이 검사가 프로세스를 본다."""


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
    """게임 = 자기 PID를 파일에 한 줄 더하고 자는 파이썬. (워크스페이스, PID 파일)."""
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
    return root, pids


def _graphs(root: Path, *, allow_multiple: bool = False) -> None:
    launch: dict[str, Any] = {"timeout_ms": WAIT_MS}
    if allow_multiple:
        launch["allow_multiple"] = True
    (
        GraphBuilder("subgraph", interface=subgraph_interface(exits={"done": "ok"}))
        .entry("n_launch")
        .node(
            "n_launch", "core.app.launch", inputs=launch, next={"attached": "n_x", "timeout": "n_x"}
        )
        .exit("n_x", "done")
        .write(root, SUB)
    )
    (
        GraphBuilder()
        .entry("n_call")
        .call("n_call", SUB, next={"done": "n_pass"})
        .node("n_pass", "core.test.pass")
        .write(root, GRAPH)
    )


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


def _launched(result: dict[str, Any]) -> dict[str, Any]:
    """`app.launch` 결과에서 UX16 F1 경고(`foreign_game_pids`)를 뺀 것 — 게임 대역이 파이썬이라
    검사 프로세스들이 같은 실행 파일의 낯선 프로세스로 보인다."""
    return {k: v for k, v in result.items() if k != "foreign_game_pids"}


def _run_json(started: dict[str, Any]) -> dict[str, Any]:
    return json.loads((Path(started["run_dir"]) / "run.json").read_text("utf-8"))


def _logs(started: dict[str, Any]) -> list[str]:
    lines = (Path(started["run_dir"]) / "events.jsonl").read_text("utf-8").splitlines()
    events = [json.loads(line) for line in lines if line.strip()]
    return [str(e.get("message")) for e in events if e.get("event") == "log"]


def _wait_end(ui: Any, run_id: str) -> None:
    status = ui.call("run.status", {"run_id": run_id, "wait_ms": 60000}, timeout=120)
    assert status["state"] == "ended", status


def test_run_replaces_human_game_and_cleans_up(tmp_path: Path) -> None:
    root, pids = _workspace(tmp_path)
    _graphs(root)
    with _cleanup(pids) as extra, ThreadDaemon(root) as d, d.client() as ui:
        human = ui.call("app.launch", {})["pid"]
        wait_until(lambda: _pids(pids) == [human], timeout=30)
        # Kookabug이 기억하지 않는 같은 실행 파일의 프로세스 (바깥에서 켠 에디터 등)
        stranger = subprocess.Popen([PYTHON, "-c", "import time; time.sleep(120)"])
        extra.append(stranger.pid)
        started = ui.call("run.start", {"path": GRAPH})
        # 실행이 띄운 게임이 뜨면 사람 게임은 이미 끝나 있다 — 게임은 하나
        wait_until(lambda: len(_pids(pids)) == 2, timeout=60)
        run_game = _pids(pids)[1]
        assert not alive(human)
        assert alive(run_game)
        assert stranger.poll() is None
        _wait_end(ui, started["run_id"])
        record = _run_json(started)
        assert record["verdict"] == "pass", record
        assert any(f"PID {human}(사람이 띄움)을 끄고 새로 띄웠다" in m for m in _logs(started))
        # B3: 실행이 서브그래프에서 띄운 게임은 실행이 끝나면 끝난다
        wait_until(lambda: not alive(run_game), timeout=30)
        assert stranger.poll() is None
        # 사람이 다시 띄우면 새 게임 (끝난 기억은 끌 것이 없다)
        again = ui.call("app.launch", {})
        assert "replaced_pid" not in again
        wait_until(lambda: len(_pids(pids)) == 3, timeout=30)
        assert alive(again["pid"])


def test_allow_multiple_keeps_both(tmp_path: Path) -> None:
    root, pids = _workspace(tmp_path)
    _graphs(root, allow_multiple=True)
    with _cleanup(pids), ThreadDaemon(root) as d, d.client() as ui:
        human = ui.call("app.launch", {})["pid"]
        wait_until(lambda: _pids(pids) == [human], timeout=30)
        started = ui.call("run.start", {"path": GRAPH})
        wait_until(lambda: len(_pids(pids)) == 2, timeout=60)
        run_game = _pids(pids)[1]
        assert alive(human) and alive(run_game)
        _wait_end(ui, started["run_id"])
        assert _run_json(started)["verdict"] == "pass"
        assert not any("끄고 새로 띄웠다" in m for m in _logs(started))
        wait_until(lambda: not alive(run_game), timeout=30)
        assert alive(human)


def test_game_in_use_by_job_stops_nothing(tmp_path: Path) -> None:
    root, pids = _workspace(tmp_path)
    _graphs(root)
    with _cleanup(pids), ThreadDaemon(root) as d:
        job = d.begin_job({"playbook": "entry"})
        agent = {**AGENT, "id": job["agent_id"], "job_token": job["token"]}
        with d.client(agent) as conn, d.client() as ui:
            job_game = conn.call("app.launch", {})["pid"]
            wait_until(lambda: _pids(pids) == [job_game], timeout=30)
            # 사람이 작업 중에 그래프를 돌리면: 작업의 게임을 끄지 않고 멈춘다
            started = ui.call("run.start", {"path": GRAPH})
            _wait_end(ui, started["run_id"])
            record = _run_json(started)
            assert record["verdict"] == "error" and record["code"] == "game_in_use", record
            assert alive(job_game)
            assert _pids(pids) == [job_game]  # 새로 띄우지 않았다
            # 같은 작업의 실행은 자기 게임을 끄고 띄운다
            own = conn.call("run.start", {"path": GRAPH}, call=1)
            wait_until(lambda: len(_pids(pids)) == 2, timeout=60)
            assert not alive(job_game)
            _wait_end(ui, own["run_id"])


def test_human_game_reused_by_job_is_in_use(tmp_path: Path) -> None:
    """작업 Agent가 사람 게임을 `reused`로 쓰는 중이면 사람이 돌린 실행도 그 게임을 끄지 않는다.
    그 작업의 실행은 끄고 새로 띄운다."""
    root, pids = _workspace(tmp_path)
    _graphs(root)
    with _cleanup(pids), ThreadDaemon(root) as d, d.client() as ui:
        human = ui.call("app.launch", {})["pid"]
        wait_until(lambda: _pids(pids) == [human], timeout=30)
        job = d.begin_job({"playbook": "entry"})
        agent = {**AGENT, "id": job["agent_id"], "job_token": job["token"]}
        with d.client(agent) as conn:
            assert _launched(conn.call("app.launch", {})) == {"pid": human, "reused": True}
            started = ui.call("run.start", {"path": GRAPH})
            _wait_end(ui, started["run_id"])
            record = _run_json(started)
            assert record["verdict"] == "error" and record["code"] == "game_in_use", record
            assert alive(human) and _pids(pids) == [human]
            own = conn.call("run.start", {"path": GRAPH}, call=1)
            wait_until(lambda: len(_pids(pids)) == 2, timeout=60)
            assert not alive(human)
            _wait_end(ui, own["run_id"])


def test_app_launch_replaces_other_agent_unless_exploring(tmp_path: Path) -> None:
    root, pids = _workspace(tmp_path)
    with (
        _cleanup(pids),
        ThreadDaemon(root) as d,
        d.client() as ui,
        d.client(AGENT) as agent,
        d.client(OTHER) as other,
    ):
        first = agent.call("app.launch", {})["pid"]
        second = other.call("app.launch", {})
        # 다른 Agent가 띄운 같은 게임도 끝낸다 (같은 계정 두 번 로그인 방지)
        assert second["replaced_pid"] == first
        wait_until(lambda: not alive(first), timeout=15)
        # 탐색 중인 Agent의 게임은 쓰는 중 — 사람 띄우기가 아무것도 끄지 않고 멈춘다
        other.call("explore.start", {"title": "ux13"})
        with pytest.raises(DaemonError) as caught:
            ui.call("app.launch", {})
        assert caught.value.kind == "game_in_use"
        assert alive(second["pid"])
        other.call("explore.end", {})
        human = ui.call("app.launch", {})
        assert human["replaced_pid"] == second["pid"]
        wait_until(lambda: not alive(second["pid"]), timeout=15)
        # 그동안 게임은 늘 하나였다 — 마지막 것만 살아 있다
        time.sleep(0.2)
        assert [p for p in _pids(pids) if alive(p)] == [human["pid"]]


# ---------------------------------------------------------------- 검수 1 (UX13·14) 수정


def test_job_using_human_game_via_fallback_is_in_use(tmp_path: Path) -> None:
    """검수 1 High (probe P2): 작업 Agent가 `kb_app_launch` 없이 `@game` 대체(사람 게임)로 쓰는
    중이면 사람이 돌린 그래프 실행이 그 게임을 끄지 않고 `game_in_use`로 멈춘다."""
    from kookabug_core.permissions import Principal

    root, pids = _workspace(tmp_path)
    _graphs(root)
    with _cleanup(pids), ThreadDaemon(root) as d, d.client() as ui:
        human = ui.call("app.launch", {})["pid"]
        wait_until(lambda: _pids(pids) == [human], timeout=30)
        job = d.begin_job({"playbook": "entry"})
        principal = Principal("agent", job["agent_id"], attended=False, job=job["job"])
        ref = d.daemon.game.get(principal)
        assert ref is not None and ref.pid == human  # 자기 기억 없음 — 사람 게임 대체
        started = ui.call("run.start", {"path": GRAPH})
        _wait_end(ui, started["run_id"])
        record = _run_json(started)
        assert record["verdict"] == "error" and record["code"] == "game_in_use", record
        assert alive(human) and _pids(pids) == [human]
        # 사람이 다시 띄우기는 작업 중이라 그 전에 막힌다 (`job_active` — 탐색 Agent의 대체 사용은
        # test_exploring_agent_on_human_game_is_in_use가 daemon `_stop_same`으로 본다)
        with pytest.raises(DaemonError) as caught:
            ui.call("app.launch", {})
        assert caught.value.kind == "job_active"
        assert alive(human)


def test_exploring_agent_on_human_game_is_in_use(tmp_path: Path) -> None:
    """탐색 세션이 열린 Agent가 사람 게임을 대체로 쓰면 사람 띄우기가 그 게임을 끄지 않는다."""
    root, pids = _workspace(tmp_path)
    with _cleanup(pids), ThreadDaemon(root) as d, d.client() as ui, d.client(OTHER) as other:
        human = ui.call("app.launch", {})["pid"]
        wait_until(lambda: _pids(pids) == [human], timeout=30)
        other.call("explore.start", {"title": "ux13-fallback"})
        with pytest.raises(DaemonError) as caught:
            ui.call("app.launch", {})
        assert caught.value.kind == "game_in_use"
        assert alive(human)
        other.call("explore.end", {})
        again = ui.call("app.launch", {})
        assert again["replaced_pid"] == human


def test_agent_never_stops_human_game(tmp_path: Path) -> None:
    """검수 1 Low: 사람 게임의 생성 시각을 못 읽어 재사용 기억이 없어도 Agent 띄우기는 사람 게임을
    끄지 않는다 (`game_in_use`)."""
    root, pids = _workspace(tmp_path)
    with _cleanup(pids), ThreadDaemon(root) as d, d.client() as ui, d.client(AGENT) as agent:
        human = ui.call("app.launch", {})["pid"]
        wait_until(lambda: _pids(pids) == [human], timeout=30)
        d.daemon.game._human = None  # pyright: ignore[reportPrivateUsage] — 생성 시각 못 읽음 흉내
        with pytest.raises(DaemonError) as caught:
            agent.call("app.launch", {})
        assert caught.value.kind == "game_in_use"
        assert alive(human) and _pids(pids) == [human]


def test_verify_run_counts_own_job_explore_as_own(tmp_path: Path) -> None:
    """검수 2 Mid (probe P3): 작업 Agent가 사람 게임을 재사용하고 탐색 세션을 연 채 자동 채택을
    요청하면, 그 작업을 대신 도는 검증 실행 주체에게도 그 탐색은 자기 것이다(쓰는 중 아님). 다른
    작업의 주체에게는 여전히 쓰는 중이다."""
    from kookabug_core.permissions import Principal

    root, pids = _workspace(tmp_path)
    with _cleanup(pids), ThreadDaemon(root) as d, d.client() as ui:
        human = ui.call("app.launch", {})["pid"]
        wait_until(lambda: _pids(pids) == [human], timeout=30)
        job = d.begin_job({"playbook": "repair"})
        agent = {**AGENT, "id": job["agent_id"], "job_token": job["token"]}
        with d.client(agent) as conn:
            assert _launched(conn.call("app.launch", {})) == {"pid": human, "reused": True}
            conn.call("explore.start", {"title": "수리 전 탐색"})
            manager = d.daemon.run_manager

            def in_use(principal: Principal) -> list[bool]:
                return [g.in_use for g in manager.known_games(principal) if g.pid == human]

            own = Principal("agent", job["agent_id"], attended=False, job=job["job"])
            verify = Principal("agent", "kookabug:adopt", attended=False, job=job["job"])
            other = Principal("agent", "kookabug:adopt", attended=False, job="j-other")
            assert in_use(own) == [False]
            assert in_use(verify) == [False]
            assert in_use(other) == [True]
            assert in_use(Principal("user", "ui", attended=True)) == [True]


class _StubJob:
    """런처형 게임 Job 대역: 띄운 런처와 그 아래 실제 게임."""

    closed = False
    name = None

    def __init__(self, pids: list[int]) -> None:
        self._pids = pids

    def process_ids(self) -> list[int]:
        return list(self._pids)


def test_in_use_matches_launcher_children(tmp_path: Path) -> None:
    """검수 1 High (2): `@game`이 런처 아래 실제 게임 PID(제목 창으로 기억)여도 그 게임 Job 안이면
    쓰는 중이다."""
    from kookabug_core.permissions import Principal
    from kookabug_daemon.game_window import GameRef
    from kookabug_daemon.launched import Launched

    root, _ = _workspace(tmp_path)
    with ThreadDaemon(root) as d:
        manager = d.daemon.run_manager
        launcher = Launched(4001, None, _StubJob([4001, 4002]), executable="game.exe")
        job = d.begin_job({"playbook": "entry"})
        key = f"job:{job['job']}"
        d.daemon.game._refs[key] = GameRef(4002, "1")  # pyright: ignore[reportPrivateUsage]
        assert manager._in_use("agent:someone", launcher, None)  # pyright: ignore[reportPrivateUsage]
        # 그 작업 자신에게는 쓰는 중이 아니다
        own = Principal("agent", job["agent_id"], attended=False, job=job["job"])
        assert not manager._in_use("agent:someone", launcher, own)  # pyright: ignore[reportPrivateUsage]
        # Job 밖 PID면 쓰는 중이 아니다
        other = Launched(5001, None, _StubJob([5001]), executable="game.exe")
        assert not manager._in_use("agent:someone", other, None)  # pyright: ignore[reportPrivateUsage]
