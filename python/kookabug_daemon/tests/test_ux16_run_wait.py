"""UX16 A1 — `run.status` 오래 기다리기·주의 사건에 일찍 돌려주기·진행 요약 (가짜 실행).

실행 관리자 대역이 시간에 따라 이벤트를 늘린다. 처리기(`methods.run._status`)를 그대로 부른다.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from kookabug_core.permissions import Principal
from kookabug_daemon.methods import Call
from kookabug_daemon.methods import run as run_methods
from kookabug_daemon.run_progress import progress


@dataclass
class FakeManager:
    """`at`초 뒤에 나타나는 이벤트 목록, `end_at`초 뒤에 끝남."""

    folder: Path
    timeline: list[tuple[float, dict[str, Any]]]
    end_at: float
    began: float = field(default_factory=time.monotonic)

    def _now(self) -> float:
        return time.monotonic() - self.began

    def recent_events(self, run_id: str) -> list[dict[str, Any]]:
        now = self._now()
        out = [dict(e, seq=i + 1) for i, (at, e) in enumerate(self.timeline) if at <= now]
        return out

    def status(self, run_id: str) -> dict[str, Any]:
        events = self.recent_events(run_id)
        ended = self._now() >= self.end_at
        return {
            "run_id": run_id,
            "run_dir": str(self.folder),
            "graph": "tests/t.graph.json",
            "state": "ended" if ended else "running",
            "started_at": "2026-11-19T00:00:00+00:00",
            "last_seq": len(events),
            "outcome": {"verdict": "pass"} if ended else None,
            "calls": {},
        }


@dataclass
class FakeDaemon:
    run_manager: FakeManager
    jobs: Any = None


def call(
    manager: FakeManager, params: Mapping[str, Any], kind: Literal["user", "agent"] = "agent"
) -> dict[str, Any]:
    principal = Principal(kind, "agent-ux16" if kind == "agent" else "u", attended=False)
    c = Call(
        FakeDaemon(manager),  # pyright: ignore[reportArgumentType]
        principal,
        1,
        "run.status",
        {"run_id": "r1", **params},
    )
    return asyncio.run(run_methods._status(c))  # pyright: ignore[reportPrivateUsage]


def step(n: int, node: str, path: list[str] | None = None) -> dict[str, Any]:
    return {"event": "step.start", "step": f"s{n}", "node": node, "path": path or [node]}


def end(n: int, status: str = "success", exit: str = "done", **extra: Any) -> dict[str, Any]:
    return {"event": "step.end", "step": f"s{n}", "status": status, "exit": exit, **extra}


def test_wait_limit_is_ten_minutes() -> None:
    assert run_methods.MAX_WAIT_MS == 600_000


def test_returns_early_on_attention_with_progress(tmp_path: Path) -> None:
    timeline = [
        (0.0, {"event": "run.start"}),
        (0.0, step(1, "n_wait")),
        (0.6, end(1, "fail", "not_found")),  # 처리 안 된 fail (스냅샷 없음 = 모름) — 주의 사건
        (0.6, step(2, "n_retry")),
    ]
    manager = FakeManager(tmp_path, timeline, end_at=30.0)
    began = time.monotonic()
    got = call(manager, {"wait_ms": 600_000})
    took = time.monotonic() - began
    assert got["state"] == "running"
    assert took < 10, took  # 끝(30초)이나 상한(10분)까지 기다리지 않았다
    prog = got["progress"]
    assert prog["new_attention"] == 1
    assert prog["node"] == "n_retry"
    assert any(
        "처리 안 된 fail" in a and "n_wait" in a and "not_found" in a for a in prog["attention"]
    )
    assert isinstance(prog["elapsed_ms"], int)


def test_until_end_ignores_attention(tmp_path: Path) -> None:
    timeline = [
        (0.0, step(1, "n_a")),
        (0.3, {"event": "window.changed", "pid": 5}),
        (0.5, end(1)),
        (0.5, {"event": "run.end", "verdict": "pass"}),
    ]
    manager = FakeManager(tmp_path, timeline, end_at=4.5)
    got = call(manager, {"wait_ms": 600_000, "until": "end"})
    assert got["state"] == "ended"
    assert got["progress"]["node"] is None
    assert any("대상 창이 바뀜" in a for a in got["progress"]["attention"])


def _snapshot(folder: Path, nodes: Mapping[str, Any]) -> None:
    """실행 폴더 스냅샷의 그래프 (출구 연결을 본다)."""
    path = folder / "snapshot" / "tests" / "t.graph.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nodes": nodes}), encoding="utf-8")


def test_handled_fail_and_retry_success_do_not_return_early(tmp_path: Path) -> None:
    """UX16 2라운드 A: 출구에 다음 노드를 이은 fail 갈래와 재시도 뒤 성공(`attempt.end`)은 주의
    사건이 아니다 — 끝까지 기다린다."""
    _snapshot(
        tmp_path,
        {
            "n_find": {"type": "core.image.wait", "next": {"found": "n_pick", "timeout": "n_make"}},
            "n_make": {"type": "core.input.click", "next": {"done": "n_pass"}},
        },
    )
    timeline = [
        (0.0, step(1, "n_find")),
        (0.3, end(1, "fail", "timeout")),  # 캐릭터 없음 → 생성 (정상 갈래)
        (0.3, step(2, "n_make")),
        (0.6, {"event": "attempt.end", "step": "s2", "exit": "error", "status": "fail"}),
        (1.0, end(2, attempt=2)),  # 재시도 뒤 성공
        (2.5, {"event": "run.end", "verdict": "pass"}),
    ]
    manager = FakeManager(tmp_path, timeline, end_at=2.5)
    got = call(manager, {"wait_ms": 600_000})
    assert got["state"] == "ended"
    assert got["progress"]["attention"] == [] and got["progress"]["new_attention"] == 0


def test_unhandled_fail_and_retry_end_failure_return_early(tmp_path: Path) -> None:
    """처리되지 않은 fail(출구에 다음 노드 없음)과 재시도 끝 실패는 주의 사건이다."""
    _snapshot(
        tmp_path,
        {
            "n_find": {"type": "core.image.wait", "next": {"found": "n_pick", "timeout": "n_make"}},
            "n_check": {"type": "core.image.wait", "next": {"found": "n_pass"}},
        },
    )
    retried = [
        (0.0, step(1, "n_find")),
        (0.5, end(1, "fail", "timeout", attempt=3)),  # 이어진 출구지만 재시도 끝 실패
        (0.5, step(2, "n_make")),
    ]
    got = call(FakeManager(tmp_path, retried, end_at=30.0), {"wait_ms": 600_000})
    assert got["state"] == "running"
    assert any("재시도 끝 실패" in a for a in got["progress"]["attention"])
    unhandled = [
        (0.0, step(1, "n_check")),
        (0.5, end(1, "fail", "timeout")),  # timeout 출구에 다음 노드 없음
        (0.5, step(2, "n_other")),
    ]
    got = call(FakeManager(tmp_path, unhandled, end_at=30.0), {"wait_ms": 600_000})
    assert got["state"] == "running"
    assert any("처리 안 된 fail" in a and "n_check" in a for a in got["progress"]["attention"])


def test_returns_at_end_without_attention(tmp_path: Path) -> None:
    timeline = [(0.0, step(1, "n_a")), (0.4, end(1)), (0.4, {"event": "run.end"})]
    manager = FakeManager(tmp_path, timeline, end_at=1.0)
    began = time.monotonic()
    got = call(manager, {"wait_ms": 600_000})
    assert got["state"] == "ended" and time.monotonic() - began < 10
    assert got["progress"]["attention"] == [] and got["progress"]["new_attention"] == 0


def test_old_attention_does_not_return_early(tmp_path: Path) -> None:
    # 기다리기 전에 이미 있던 주의 사건은 일찍 돌려줄 이유가 아니다 (요약에는 남는다)
    timeline = [
        (0.0, step(1, "n_a")),
        (0.0, end(1, "error", error={"code": "window_gone"})),
        (0.0, step(2, "n_b")),
        (1.0, end(2)),
    ]
    manager = FakeManager(tmp_path, timeline, end_at=1.2)
    got = call(manager, {"wait_ms": 600_000})
    assert got["state"] == "ended"
    assert got["progress"]["new_attention"] == 0
    assert any("window_gone" in a for a in got["progress"]["attention"])


def test_ui_gets_no_progress(tmp_path: Path) -> None:
    manager = FakeManager(tmp_path, [(0.0, step(1, "n_a"))], end_at=0.0)
    got = call(manager, {}, kind="user")
    assert "progress" not in got


def test_progress_lines_and_foreign_process(tmp_path: Path) -> None:
    events = [
        {"seq": 1, **step(1, "n_a")},
        {"seq": 2, "event": "window.changed", "pid": 7},
        {"seq": 3, "event": "foreign_game_process", "pid": 99, "at": "12:00:01"},
        {"seq": 4, **end(1, "error", error={"code": "window_gone"})},
        {"seq": 5, "event": "log", "level": "info", "message": "x"},
    ]
    got = progress(tmp_path, "g", events, started_at=None, since_seq=2)
    assert got["new_attention"] == 2  # seq 3·4
    assert len(got["attention"]) == 3
    assert "PID 99" in got["attention"][1] and "바깥 원인" in got["attention"][1]
    assert got["node"] is None and got["elapsed_ms"] is None
