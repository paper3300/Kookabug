"""UX16 MCP 도구 (처리기 단위, daemon 대역) — A 실행 대기·D 자동 기록 세션·E keep_game·F1 경고.

- `kb_run_status`: 상한 600초, `until` 전달, 진행 요약(지금 노드·경과·주의 사건)과 일찍 돌아온 안내
- `kb_run_events`: 실행 중이면 "kb_run_status wait_ms로 기다린다" 안내
- `kb_explore_step`: 자동으로 연 탐색 세션·맞는 화면 없음 안내
- `kb_run_start`: `keep_game` 전달·안내, 낯선 같은 실행 파일 경고 (`kb_app_launch`도)
- 서버: progressToken이 있으면 긴 호출 동안 진행 알림
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kookabug_mcp.server import McpServer
from kookabug_mcp.tools import MAX_WAIT_MS, by_name, call_tool


class Link:
    def __init__(self, answers: Mapping[str, Any]) -> None:
        self.answers = dict(answers)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.toolsets = frozenset({"core"})
        self.root = Path(".")
        self.principal = {"kind": "agent", "id": "t"}

    def begin_tool(self) -> None:
        pass

    def end_tool(self) -> None:
        pass

    def call(self, method: str, params: Mapping[str, Any] | None = None, **_: Any) -> Any:
        self.calls.append((method, dict(params or {})))
        return self.answers[method]

    def close(self) -> None:
        pass


def run(link: Link, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return call_tool(link, by_name()[tool], args)  # pyright: ignore[reportArgumentType]


def text(result: Mapping[str, Any]) -> str:
    return str(result["content"][0]["text"])


def test_run_status_waits_up_to_ten_minutes_with_progress() -> None:
    assert MAX_WAIT_MS == 600_000
    schema = by_name()["kb_run_status"].input_schema["properties"]
    assert schema["wait_ms"]["maximum"] == 600_000 and schema["until"]["enum"] == [
        "attention",
        "end",
    ]
    status = {
        "state": "running",
        "outcome": None,
        "progress": {
            "node": "로그인 > 확인 누르기",
            "elapsed_ms": 61_500,
            "attention": ["fail 갈래: 로그인 > 팝업 기다림 (출구 timeout)"],
            "new_attention": 1,
        },
    }
    link = Link({"run.status": status})
    result = run(link, "kb_run_status", {"run": "r1", "wait_ms": 600_000, "until": "attention"})
    assert link.calls[0] == (
        "run.status",
        {"run_id": "r1", "wait_ms": 600_000, "until": "attention"},
    )
    head = text(result)
    assert "경과 61초" in head and "지금 로그인 > 확인 누르기" in head
    assert "일찍 돌려줬다" in head and "fail 갈래" in head


def test_run_events_while_running_points_to_wait() -> None:
    events = {"events": [{"seq": 1, "event": "run.start"}], "truncated": False, "classified": True}
    head = text(run(Link({"run.events": events}), "kb_run_events", {"run": "r1"}))
    assert "kb_run_status wait_ms=600000" in head and "폴링용이 아니다" in head
    ended = {**events, "events": [*events["events"], {"seq": 2, "event": "run.end"}]}
    assert "폴링용" not in text(run(Link({"run.events": ended}), "kb_run_events", {"run": "r1"}))
    assert "폴링용이 아니다" in by_name()["kb_run_events"].description


FRAME = {
    "frame_id": "f1",
    "width": 100,
    "height": 100,
    "dpi": 96,
    "client_size": [100, 100],
    "protected": {"reason": "x", "hint": "y"},
}


def test_explore_step_shows_implicit_session_and_unknown_screen() -> None:
    got = {
        "frame": FRAME,
        "changed": True,
        "waited_ms": 10,
        "window": "@game",
        "input": {"run_id": "r1", "verdict": "pass"},
        "identify": {"matches": [], "unknown": [{"key": "x"}]},
        "new_screen": False,
        "move": None,
        "explore_session": {"id": "20261119-000000-abcd", "implicit": True, "opened": True},
        "unknown_screen": True,
    }
    head = text(
        run(Link({"explore.step": got}), "kb_explore_step", {"window": "@game", "keys": "esc"})
    )
    assert "자동으로 연 탐색 세션 20261119-000000-abcd" in head
    assert "맞는 화면 없음" in head and "kb_screen_save" in head


def test_run_start_keep_game_and_foreign_warning() -> None:
    started = {
        "run_id": "r1",
        "run_dir": "x",
        "graph": "tests/a.graph.json",
        "foreign_game_pids": [77],
    }
    link = Link({"run.start": started})
    head = text(
        run(
            link,
            "kb_run_start",
            {"path": "tests/a.graph.json", "idempotency_key": "k", "keep_game": True},
        )
    )
    assert link.calls[0][1]["keep_game"] is True
    assert "keep_game" in head and "PID 77" in head and "끄지 않는다" in head
    launched = text(
        run(Link({"app.launch": {"pid": 5, "foreign_game_pids": [77, 78]}}), "kb_app_launch", {})
    )
    assert "PID 77, 78" in launched
    assert "keep_game" in by_name()["kb_run_start"].description


class Channel:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def send(self, message: Mapping[str, Any]) -> None:
        with self.lock:
            self.sent.append(dict(message))


def test_server_sends_progress_while_tool_runs() -> None:
    channel = Channel()
    slow = {"run.status": {"state": "ended", "outcome": {"verdict": "pass"}}}

    class SlowLink(Link):
        def call(self, method: str, params: Mapping[str, Any] | None = None, **kw: Any) -> Any:
            time.sleep(0.5)
            return super().call(method, params, **kw)

    server = McpServer(channel, SlowLink(slow))  # pyright: ignore[reportArgumentType]
    server.heartbeat_s = 0.1
    params = {
        "name": "kb_run_status",
        "arguments": {"run": "r1", "wait_ms": 1000},
        "_meta": {"progressToken": "p1"},
    }
    server._tool_call(7, params)  # pyright: ignore[reportPrivateUsage]
    progress = [m for m in channel.sent if m.get("method") == "notifications/progress"]
    assert progress and progress[0]["params"]["progressToken"] == "p1"
    assert channel.sent[-1]["id"] == 7  # 응답은 그대로
    # 토큰이 없으면 보내지 않는다
    quiet = Channel()
    other = McpServer(quiet, SlowLink(slow))  # pyright: ignore[reportArgumentType]
    other.heartbeat_s = 0.1
    other._tool_call(8, {"name": "kb_run_status", "arguments": {"run": "r1"}})  # pyright: ignore[reportPrivateUsage]
    assert not [m for m in quiet.sent if m.get("method") == "notifications/progress"]


def test_explore_step_reports_replaced_implicit_session() -> None:
    """UX16 검수 1 Mid: 예산을 다 쓴 자동 세션을 닫고 새로 열었으면 결과 첫 줄에 알린다."""
    frame = {"frame_id": "f1", "width": 8, "height": 8, "dpi": 96, "client_size": [8, 8]}

    class Link:
        toolsets = frozenset({"core"})
        root = Path(".")

        def __init__(self) -> None:
            self.principal = {"kind": "agent", "id": "t"}

        def begin_tool(self) -> None:
            pass

        def end_tool(self) -> None:
            pass

        def call(self, method: str, params: Any = None, **_: Any) -> Any:
            return {
                "frame": {**frame, "protected": {"reason": "secret_field", "hint": "칸"}},
                "changed": True,
                "waited_ms": 100,
                "window": "@game",
                "input": {"run_id": "r1", "verdict": "pass"},
                "identify": {"matches": [], "unknown": []},
                "new_screen": False,
                "move": None,
                "explore_session": {
                    "id": "s2",
                    "implicit": True,
                    "opened": True,
                    "replaced": {"id": "s1", "reason": "budget"},
                },
            }

    tool = by_name()["kb_explore_step"]
    got = call_tool(Link(), tool, {"window": "@game", "keys": "a"})  # pyright: ignore[reportArgumentType]
    first = got["content"][0]["text"].split("\n", 1)[0]
    assert "자동으로 연 탐색 세션 s2" in first and "s1" in first and "스텝 예산을 다 써" in first
    assert "kb_explore_start만 거부된" in by_name()["kb_explore_step"].description
