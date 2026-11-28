"""UX16 검수 1 후속 — 자동 기록 세션의 출발 화면·예산·판정 순서.

- High: `kb_input_*`(control.*)로 화면을 옮긴 뒤의 `kb_explore_step`이 세션이 기억한 옛 출발
  화면에서 이동을 기록해 자동 반영(UX15)으로 확정 지도에 넣던 것 — control.* 입력은 세션의 지금
  화면을 모름으로 바꾸고, 입력 걸음의 출발은 입력 직전 프레임의 판별이다(세션 기억과 다르면 판별 쪽)
- Mid: `kb_input_*`는 자동 세션 예산을 쓰지 않는다. 예산을 다 쓴 자동 세션은 거부하지 않고 닫고
  다음 걸음이 새로 연다
- Low: 자동 세션은 판정 뒤에 연다 (거부 정책이면 세션 폴더가 생기지 않는다)

실제 daemon(ThreadDaemon)과 가짜 예제 게임(실제 runner 제어 실행), 화면 자동 반영 켬(워크스페이스
기본값과 같음).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from helpers.cli import cli_env

from kb_testing.daemon import ThreadDaemon
from kb_testing.fake_game import START_BUTTON, WINDOW, FakeGame, make_fake_game
from kookabug_daemon.explore import ExploreSessions
from kookabug_daemon.protocol import RequestFailed

pytestmark = [pytest.mark.process, pytest.mark.timeout(300)]

AGENT = {"kind": "agent", "name": "mcp", "version": "0", "id": "agent-ux16o", "attended": False}
TITLE_RECT = [412, 380, 200, 64]
LOGIN_RECT = [400, 205, 320, 50]
EMPTY = [20, 20]
"""로그인 화면의 빈 곳 (눌러도 화면이 그대로)."""


@pytest.fixture
def game(tmp_path: Path) -> FakeGame:
    return make_fake_game(tmp_path, screens=False, auto_adopt=True)


def _env(game: FakeGame) -> dict[str, str]:
    tmp = game.root.parent
    env = cli_env(tmp, None)
    env["KOOKABUG_USER_CONFIG_DIR"] = str(tmp / "user")
    return env


@pytest.fixture
def daemon(game: FakeGame) -> Iterator[ThreadDaemon]:
    with game.daemon(_env(game)) as d:
        yield d


def to_scene(game: FakeGame, scene: str) -> None:
    state = game.state()
    state["scene"], state["pending"] = scene, []
    game.state_file.write_text(json.dumps(state), encoding="utf-8")


def confirmed(game: FakeGame, key: str) -> dict[str, Any] | None:
    path = game.root / "screens" / f"{key}.screen.json"
    return json.loads(path.read_text("utf-8")) if path.exists() else None


def explore_json(game: FakeGame, session: str) -> dict[str, Any]:
    path = game.root / "screens" / "_explored" / session / "explore.json"
    return json.loads(path.read_text(encoding="utf-8"))


def candidate(game: FakeGame, session: str, key: str) -> dict[str, Any]:
    path = game.root / "screens" / "_explored" / session / f"{key}.screen.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _map_title_and_login(agent: Any, game: FakeGame) -> str:
    """세션 없이 걸어 자동 세션을 열고 login·title을 저장한다. 끝나면 게임·세션 모두 title."""
    agent.call("explore.step", {"window": WINDOW}, timeout=120)  # @game 기억 (입력 없음)
    step = agent.call("explore.step", {"window": "@game", "point": list(START_BUTTON)}, timeout=120)
    assert step["explore_session"]["implicit"] is True
    agent.call(
        "screens.save",
        {
            "key": "login",
            "frame_id": step["frame"]["frame_id"],
            "detect": {"all": [{"image": LOGIN_RECT}]},
        },
        timeout=120,
    )
    to_scene(game, "title")
    back = agent.call("explore.step", {"window": "@game"}, timeout=120)
    agent.call(
        "screens.save",
        {
            "key": "title",
            "frame_id": back["frame"]["frame_id"],
            "detect": {"all": [{"image": TITLE_RECT}]},
        },
        timeout=120,
    )
    return str(step["explore_session"]["id"])


def _moves_from(game: FakeGame, session: str, key: str) -> list[dict[str, Any]]:
    """그 화면에서 나가는 이동 — 세션 후보 카드와 확정 카드 둘 다."""
    out = list(candidate(game, session, key).get("moves") or [])
    card = confirmed(game, key)
    if card is not None:
        out += list(card.get("moves") or [])
    return out


def test_input_tool_then_step_does_not_record_from_stale_origin(
    game: FakeGame, daemon: ThreadDaemon
) -> None:
    """리뷰 재현 (UX16 검수 1 High): title을 기억한 자동 세션에서 kb_input_click으로 login으로 옮긴
    뒤 login의 빈 곳을 누르는 걸음은 title → login 이동을 기록하지 않고, 확정 지도에도 안 들어간다.
    kb_input_*는 자동 세션 예산을 쓰지 않는다 (UX16 검수 1 Mid)."""
    with daemon.client(AGENT) as agent:
        session = _map_title_and_login(agent, game)
        steps = explore_json(game, session)["steps"]
        agent.call("control.click", {"window": WINDOW, "point": list(START_BUTTON)}, timeout=120)
        assert game.state()["scene"] == "login"
        assert explore_json(game, session)["steps"] == steps  # 자동 세션 예산을 쓰지 않음
        wrong = agent.call("explore.step", {"window": "@game", "point": EMPTY}, timeout=120)
        assert wrong["explore_session"] == {"id": session, "implicit": True, "opened": False}
        assert wrong["move"] is None
        assert [m["id"] if "id" in m else m["key"] for m in wrong["identify"]["matches"]] == [
            "login"
        ]
        # 확정 지도·세션 후보 어디에도 title → login 이동이 없다
        assert not [m for m in _moves_from(game, session, "title") if m.get("to") == "login"]
        # 그다음 걸음은 판별한 지금 화면(login)에서 이어 간다
        assert explore_json(game, session)["steps"] == steps + 1


def test_step_origin_follows_before_frame_when_session_memory_differs(
    game: FakeGame, daemon: ThreadDaemon
) -> None:
    """세션 기억(login)과 입력 직전 프레임의 판별(title)이 다르면 판별 쪽 출발로 기록한다 — 게임
    화면이 Kookabug 밖에서 바뀐 경우."""
    with daemon.client(AGENT) as agent:
        session = _map_title_and_login(agent, game)
        to_scene(game, "login")
        here = agent.call("explore.step", {"window": "@game"}, timeout=120)
        assert [m.get("key") or m.get("id") for m in here["identify"]["matches"]] == ["login"]
        # 세션은 login을 기억한다. 게임만 title로 돌린다 (사람·다른 프로그램)
        to_scene(game, "title")
        step = agent.call(
            "explore.step", {"window": "@game", "point": list(START_BUTTON)}, timeout=120
        )
        assert game.state()["scene"] == "login"
        assert step["move"] is not None
        assert (step["move"]["from"], step["move"]["to"]) == ("title", "login")
        assert [m["to"] for m in _moves_from(game, session, "title")].count("login") >= 1


def test_spent_implicit_session_closes_and_next_step_opens_new(
    game: FakeGame, daemon: ThreadDaemon
) -> None:
    """예산을 다 쓴 자동 세션은 거부하지 않는다 — 다음 걸음이 닫고 새 자동 세션을 연다."""
    with daemon.client(AGENT) as agent:
        first = agent.call(
            "explore.step", {"window": WINDOW, "point": list(START_BUTTON)}, timeout=120
        )
        old = first["explore_session"]["id"]
        [live] = [s for s in daemon.daemon.explore._active.values() if s.id == old]
        with live.budget:
            live.steps = live.max_steps
        to_scene(game, "title")
        step = agent.call(
            "explore.step", {"window": "@game", "point": list(START_BUTTON)}, timeout=120
        )
        auto = step["explore_session"]
        assert auto["opened"] is True and auto["implicit"] is True and auto["id"] != old
        assert auto["replaced"] == {"id": old, "reason": "budget"}
        assert explore_json(game, old)["status"] == "ended"
        assert explore_json(game, auto["id"])["steps"] == 1


def test_denied_step_opens_no_implicit_session(game: FakeGame) -> None:
    """자동 세션은 판정 뒤에 연다 (UX16 검수 1 Low): 거부 정책이면 세션 폴더가 생기지 않는다."""
    local = game.root / ".kookabug" / "local.json"
    body = json.loads(local.read_text("utf-8"))
    body["permissions"] = {
        "preset": "full",
        "rules": [{"rule": "kb_explore_step", "verdict": "deny"}],
    }
    local.write_text(json.dumps(body), encoding="utf-8")
    with game.daemon(_env(game)) as d, d.client(AGENT) as agent:
        with pytest.raises(Exception) as caught:
            agent.call("explore.step", {"window": WINDOW, "point": list(START_BUTTON)}, timeout=120)
        assert "permission_denied" in str(caught.value) or (
            getattr(caught.value, "kind", "") == "permission_denied"
        )
        explored = game.root / "screens" / "_explored"
        assert not explored.exists() or not any(explored.iterdir())
        assert game.state()["scene"] == "title"


def test_reserve_budget_rules(tmp_path: Path) -> None:
    """세션 표 단위: kb_input_*는 자동 세션 칸을 쓰지 않는다, 직접 연 세션은 그대로 쓴다, 자동 세션
    예산 소진 거부 문구는 자동 세션임을 알린다, 다 쓴 자동 세션은 다음 걸음이 닫고 새로 연다."""
    root = tmp_path / "ws"
    root.mkdir()
    sessions = ExploreSessions(root)
    auto, opened = sessions.open_implicit(7, "agent-a", "mcp", "@game")
    assert opened
    free = sessions.reserve(7, input_tool=True)
    assert free is not None and free.session is auto and not free.charged
    assert auto.reserved == 0
    free.commit()
    assert auto.steps == 0
    with auto.budget:
        auto.steps = auto.max_steps
    assert sessions.reserve(7, input_tool=True) is not None  # 입력 도구는 막히지 않는다
    with pytest.raises(RequestFailed) as caught:
        sessions.reserve(7)
    assert caught.value.code == "explore_budget_exhausted"
    assert "자동 기록 탐색 세션" in str(caught.value) and "새로 연다" in str(caught.value)
    fresh, opened = sessions.open_implicit(7, "agent-a", "mcp", "@game")
    assert opened and fresh.id != auto.id
    assert fresh.replaced == {"id": auto.id, "reason": "budget"}
    # 직접 연 세션: 입력 도구도 칸을 쓰고, 다 쓰면 그대로 거부
    sessions.end(7)
    manual = sessions.start(7, "agent-a", "mcp", "직접", None, None, 1)
    held = sessions.reserve(7, input_tool=True)
    assert held is not None and held.charged
    held.commit()
    assert manual.steps == 1
    with pytest.raises(RequestFailed) as caught:
        sessions.reserve(7, input_tool=True)
    assert "kb_explore_end" in str(caught.value) and "자동" not in str(caught.value)


# -------------------------------------------- UX16 검수 2 Mid 1: 판별할 수 없는 세션 기억


def test_unconditioned_popup_memory_keeps_origin(game: FakeGame, daemon: ThreadDaemon) -> None:
    """리뷰 재현 (검수 2 Mid 1): 세션 기억이 판정 조건 없이 저장한 팝업(notice)이고 화면이
    그대로면, 뒤 화면(title)이 맞아도 출발은 기억(notice) — 팝업에서 누른 이동이 title 확정
    카드로 가지 않는다."""
    with daemon.client(AGENT) as agent:
        session = agent.call("explore.start", {"title": "조건 없음", "window": WINDOW})["session"]
        first = agent.call("explore.step", {"window": "@game"}, timeout=120)
        agent.call(
            "screens.save",
            {
                "key": "title",
                "frame_id": first["frame"]["frame_id"],
                "detect": {"all": [{"image": TITLE_RECT}]},
            },
            timeout=120,
        )
        again = agent.call("explore.step", {"window": "@game"}, timeout=120)
        agent.call(
            "screens.save",
            {"key": "notice", "frame_id": again["frame"]["frame_id"], "kind": "popup"},
            timeout=120,
        )
        moved = agent.call(
            "explore.step", {"window": "@game", "point": list(START_BUTTON)}, timeout=120
        )
        assert moved["move"] is not None and moved["move"]["from"] == "notice"
        agent.call(
            "screens.save",
            {
                "key": "login",
                "frame_id": moved["frame"]["frame_id"],
                "detect": {"all": [{"image": LOGIN_RECT}]},
            },
            timeout=120,
        )
        title_card = confirmed(game, "title") or {}
        assert not [m for m in title_card.get("moves") or [] if m.get("to") == "login"]
        notice = candidate(game, session, "notice")
        assert [m.get("to") for m in notice.get("moves") or []] == ["login"]
        agent.call("explore.end", {})


def test_unconditioned_memory_yields_when_frame_changed(
    game: FakeGame, daemon: ThreadDaemon
) -> None:
    """판별할 수 없는 기억이어도 입력 직전 화면이 직전 걸음과 다르면 판별 쪽을 출발로 쓴다."""
    with daemon.client(AGENT) as agent:
        agent.call("explore.start", {"title": "바뀜", "window": WINDOW})
        first = agent.call("explore.step", {"window": "@game"}, timeout=120)
        agent.call(
            "screens.save",
            {
                "key": "title",
                "frame_id": first["frame"]["frame_id"],
                "detect": {"all": [{"image": TITLE_RECT}]},
            },
            timeout=120,
        )
        login = agent.call(
            "explore.step", {"window": "@game", "point": list(START_BUTTON)}, timeout=120
        )
        for key, extra in (
            ("login", {"detect": {"all": [{"image": LOGIN_RECT}]}}),
            ("notice", {"kind": "popup"}),  # 조건 없는 팝업 — 세션 기억 = notice
        ):
            agent.call(
                "screens.save",
                {"key": key, "frame_id": login["frame"]["frame_id"], **extra},
                timeout=120,
            )
        to_scene(game, "title")  # 화면이 바뀌었다 (직전 걸음 프레임 = 로그인)
        moved = agent.call(
            "explore.step", {"window": "@game", "point": list(START_BUTTON)}, timeout=120
        )
        assert moved["move"] is not None
        assert (moved["move"]["from"], moved["move"]["to"]) == ("title", "login")
        agent.call("explore.end", {})
