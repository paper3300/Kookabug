"""UX16 검수 2 Mid 2: 자동 기록 세션에서는 `kb_input_*`(control 도구)에 "이 탐색 동안 허용"을 주지
않는다 — `kb_input_*`는 자동 세션 예산을 쓰지 않아 범위가 끝나지 않으므로. 카드는 한 번 허용·거부만,
다음 입력은 다시 묻는다. 직접 연 세션은 지금처럼 `allow_session`이 있다.

실제 daemon과 가짜 예제 게임(실제 runner 제어 실행), 프리셋 explorer(control ask), 사람이 보는
Agent.
"""

from __future__ import annotations

import queue
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from helpers.cli import cli_env

from kb_testing.daemon import ThreadDaemon
from kb_testing.fake_game import WINDOW, FakeGame, make_fake_game

pytestmark = [pytest.mark.process, pytest.mark.timeout(300)]

AGENT = {"kind": "agent", "name": "mcp", "version": "0", "id": "agent-ux16s", "attended": True}
KEY = {"window": WINDOW, "keys": "a"}
EMPTY = [20, 20]


@pytest.fixture
def daemon(tmp_path: Path) -> Iterator[ThreadDaemon]:
    game: FakeGame = make_fake_game(tmp_path, permissions={"preset": "explorer"}, screens=False)
    env = cli_env(tmp_path, None)
    env["KOOKABUG_USER_CONFIG_DIR"] = str(tmp_path / "user")
    with game.daemon(env) as d:
        yield d


def asked(client: Any, timeout: float = 15) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while (left := deadline - time.monotonic()) > 0:
        try:
            message = client.notifications.get(timeout=left)
        except queue.Empty:
            break
        if message.get("method") == "approval.requested":
            return message["params"]
    raise AssertionError("approval.requested 없음")


def answer(ui: Any, agent: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """요청을 보내고 카드를 받아 한 번 허용한다. (카드, 결과)."""
    future = agent.request(method, params)
    card = asked(ui)
    ui.call("approval.respond", {"id": card["id"], "verdict": "allow_once"})
    return {"card": card, "result": future.result(120)}


def test_implicit_session_input_tool_card_has_no_allow_session(daemon: ThreadDaemon) -> None:
    with daemon.client() as ui, daemon.client(AGENT) as agent:
        first = answer(ui, agent, "explore.step", {"window": WINDOW, "point": EMPTY})
        opened = first["result"]["explore_session"]
        assert opened["implicit"] is True
        for _ in range(2):
            got = answer(ui, agent, "control.key", KEY)  # 두 번째도 다시 묻는다
            assert got["card"].get("session") is None  # 한 번 허용·거부만
            assert got["result"]["verdict"] == "pass"
        # 범위가 이미 있어도(이전 판에서 준 것 등) 자동 세션에서는 control 도구에 쓰지 않는다
        [live] = [s for s in daemon.daemon.explore._active.values() if s.id == opened["id"]]
        scopes = daemon.daemon.approvals._scopes  # pyright: ignore[reportPrivateUsage]
        scopes.add((live.connection, live.id, "kb_input_key", WINDOW))
        assert answer(ui, agent, "control.key", KEY)["result"]["verdict"] == "pass"  # 다시 묻는다
        # kb_explore_step 카드는 자동 세션에서도 allow_session을 준다
        step = agent.request("explore.step", {"window": WINDOW, "point": EMPTY})
        card = asked(ui)
        assert card.get("session") is not None and card["session"]["id"] == opened["id"]
        ui.call("approval.respond", {"id": card["id"], "verdict": "allow_once"})
        step.result(120)


def test_direct_session_input_tool_still_offers_allow_session(daemon: ThreadDaemon) -> None:
    with daemon.client() as ui, daemon.client(AGENT) as agent:
        session = agent.call("explore.start", {"title": "직접", "window": WINDOW})["session"]
        future = agent.request("control.key", KEY)
        card = asked(ui)
        assert card.get("session") is not None and card["session"]["id"] == session
        ui.call("approval.respond", {"id": card["id"], "verdict": "allow_session"})
        assert future.result(120)["verdict"] == "pass"
        assert agent.call("control.key", KEY, timeout=120)["verdict"] == "pass"  # 묻지 않음
        agent.call("explore.end", {})
