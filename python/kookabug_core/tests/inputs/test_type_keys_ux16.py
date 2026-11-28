"""UX16 B: 키로 글자 입력 (`type_text(method="keys")`).

- 글자마다 지금 자판의 가상 키(+shift)를 `tap` 하나로 — 백엔드가 누르기·떼기를 한 번에 보낸다
- 자판에 없는 글자가 있으면 아무것도 보내지 않고 `key_unknown`(그 글자, 비밀값이면 자리만)
- 중간 실패(SendInput 일부만)·취소(글자 사이 게이트) 때 shift 등 키가 눌린 채 남지 않는다
- `tap`이 없는 백엔드(훅)는 기록하는 누르기·떼기 원시 동작으로 나눈다
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from helpers.graphs import GraphBuilder
from helpers.runner import RunnerHarness

from kb_testing.proc import Spawned, read_fake_input_log
from kookabug_core.engine.errors import EngineError
from kookabug_core.inputs import ClientPoint, FakeBackend, GuardedOp, HookedBackend, InputActor
from kookabug_core.inputs.keys import CharKey, KeyUnknown, char_keys, us_char_key
from kookabug_sdk.context import Cancelled
from kookabug_sdk.types import Point, Secret

LINE = "Ab.G_x=1 !"
"""영문·숫자·기호, shift가 필요한 글자(A·G·_·!) 포함 한 줄."""

# LINE의 글자별 (shift, 키)
EXPECTED: list[tuple[bool, str]] = [
    (True, "a"),
    (False, "b"),
    (False, "."),
    (True, "g"),
    (True, "-"),
    (False, "x"),
    (False, "="),
    (False, "1"),
    (False, "space"),
    (True, "1"),
]


def tapped_ops() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for shift, key in EXPECTED:
        downs = ["shift", key] if shift else [key]
        out += [("down", k) for k in downs] + [("up", k) for k in reversed(downs)]
    return out


def ops(log: Path) -> list[tuple[str, str]]:
    return [(line["op"], line.get("key", "")) for line in read_fake_input_log(log)]


def balanced(log: Path) -> bool:
    """가짜 기록에서 키마다 누르기 수 = 떼기 수 (눌린 채 남은 키가 없다)."""
    count: dict[str, int] = {}
    for op, key in ops(log):
        if op in ("down", "up"):
            count[key] = count.get(key, 0) + (1 if op == "down" else -1)
    return all(v == 0 for v in count.values())


# ---------------------------------------------------------------- 글자 → 키


def test_us_layout_maps_line() -> None:
    assert [(k.shift, k.name) for k in char_keys(LINE)] == EXPECTED
    assert us_char_key("~") == CharKey("`", shift=True)
    assert us_char_key("\t") is None
    assert us_char_key("가") is None


def test_unmappable_chars_named_or_positioned_for_secret() -> None:
    with pytest.raises(KeyUnknown) as caught:
        char_keys("ab가c\n가")
    assert caught.value.code == "key_unknown"
    assert "'가'" in caught.value.message and "'\\n'" in caught.value.message
    with pytest.raises(KeyUnknown) as hidden:
        char_keys("pw가", secret=True)
    assert "3번째" in hidden.value.message and "가" not in hidden.value.message


# ---------------------------------------------------------------- 액터 (가짜 백엔드)


def test_keys_line_tapped_in_order_without_records(tmp_path: Path) -> None:
    log = tmp_path / "input.jsonl"
    events: list[dict[str, Any]] = []
    actor = InputActor(FakeBackend(log), emit=lambda e: events.append(dict(e))).start()
    actor.type_text(LINE, method="keys", step="s1")
    assert actor.stop(10)
    assert ops(log) == tapped_ops()
    # tap은 한 번에 누르고 떼므로 입력 기록(input.down)이 없고 눌린 키도 없다
    assert events == []
    assert actor.held == []


def test_secret_keys_not_in_fake_log(tmp_path: Path) -> None:
    log = tmp_path / "input.jsonl"
    actor = InputActor(FakeBackend(log)).start()
    actor.type_text(Secret("Pw1!"), method="keys")
    assert actor.stop(10)
    lines = read_fake_input_log(log)
    assert [(line["op"], line["count"]) for line in lines] == [
        ("tap", 2),
        ("tap", 1),
        ("tap", 1),
        ("tap", 2),
    ]
    assert all("key" not in line for line in lines)


def test_unmappable_sends_nothing(tmp_path: Path) -> None:
    log = tmp_path / "input.jsonl"
    actor = InputActor(FakeBackend(log)).start()
    with pytest.raises(KeyUnknown):
        actor.type_text("cheat.a한", method="keys")
    with pytest.raises(ValueError, match="모르는 글자 입력 방법"):
        actor.type_text("a", method="bogus")  # type: ignore[arg-type]
    assert actor.stop(10)
    assert not log.exists() or ops(log) == []


def test_unicode_default_unchanged(tmp_path: Path) -> None:
    log = tmp_path / "input.jsonl"
    actor = InputActor(FakeBackend(log)).start()
    actor.type_text("aG")
    assert actor.stop(10)
    assert [line["op"] for line in read_fake_input_log(log)] == ["text", "text"]


class Guard:
    """입력 직전 확인 흉내: `on(n)`을 n번째 확인에서 부른다."""

    def __init__(self, on: Callable[[int], None]) -> None:
        self.on = on
        self.calls: list[GuardedOp] = []

    def check(self, op: GuardedOp, target: object | None, at: ClientPoint | None) -> Point | None:
        self.calls.append(op)
        self.on(len(self.calls))
        return None


def test_cancel_between_chars_leaves_no_key(tmp_path: Path) -> None:
    # 넷째 글자(G, shift 필요) 직전 확인에서 게이트를 닫는다 → 그 글자는 보내고, 다음 글자 전에
    # 취소. shift는 tap 안에서 이미 떼어 남지 않는다
    log = tmp_path / "input.jsonl"
    holder: list[InputActor] = []

    def on(n: int) -> None:
        if n == 4:
            holder[0].close_gate()

    actor = InputActor(FakeBackend(log), guard=Guard(on))
    holder.append(actor)
    actor.start()
    with pytest.raises(Cancelled):
        actor.type_text(LINE, method="keys")
    assert actor.stop(10)
    assert ops(log) == tapped_ops()[: 4 + 2 + 2 + 4]  # A(4) b(2) .(2) G(4)
    assert balanced(log)
    assert actor.held == []


def test_guard_failure_stops_line_and_releases(tmp_path: Path) -> None:
    # 셋째 글자 직전 포커스를 잃음 → 남은 글자를 보내지 않고 오류, 눌린 키 없음
    log = tmp_path / "input.jsonl"

    def on(n: int) -> None:
        if n == 3:
            raise EngineError("window_not_foreground", "확인 실패 (검사)")

    actor = InputActor(FakeBackend(log), guard=Guard(on)).start()
    with pytest.raises(EngineError):
        actor.type_text(LINE, method="keys")
    assert actor.stop(10)
    assert ops(log) == tapped_ops()[:6]
    assert balanced(log)


def test_hooked_backend_falls_back_to_recorded_down_up(tmp_path: Path) -> None:
    # tap이 없는 백엔드: 누르기·떼기 원시 동작(기록함)으로 — 결과 키 차례는 같다
    log = tmp_path / "input.jsonl"
    events: list[dict[str, Any]] = []
    gate = threading.Event()
    backend = HookedBackend(FakeBackend(log), {}, gate=gate)
    actor = InputActor(backend, emit=lambda e: events.append(dict(e)), gate=gate).start()
    actor.type_text(LINE, method="keys")
    assert actor.stop(10)
    assert ops(log) == tapped_ops()
    kinds = [e["event"] for e in events]
    assert kinds.count("input.down") == kinds.count("input.up") == len(tapped_ops()) // 2


def test_node_keys_method_through_runner(tmp_path: Path, spawned: Spawned) -> None:
    # 노드 → 스텝 ctx → 공용 입력 서비스 → runner 입력 액터 → 가짜 백엔드 (실제 runner 프로세스)
    graph = (
        GraphBuilder()
        .entry("n_type")
        .node(
            "n_type",
            "core.input.type_text",
            inputs={"text": "aG!", "method": "keys"},
            next={"done": "n_pass"},
        )
        .node("n_pass", "core.test.pass")
    )
    h = RunnerHarness.make(tmp_path, graph, plugin_modules=())
    h.start(spawned)
    done = h.finish()
    assert done.exit_code == 0, h.stderr()
    assert done.run_end is not None and done.run_end["verdict"] == "pass", done.run_end
    assert ops(h.input_log) == [
        ("down", "a"),
        ("up", "a"),
        ("down", "shift"),
        ("down", "g"),
        ("up", "g"),
        ("up", "shift"),
        ("down", "shift"),
        ("down", "1"),
        ("up", "1"),
        ("up", "shift"),
    ]
    assert done.of("input.down") == []


def test_fallback_cancel_after_shift_down_releases_shift(tmp_path: Path) -> None:
    # 기록 경로에서 shift를 누른 직후 게이트가 닫히면 RELEASE_ALL이 shift를 뗀다
    log = tmp_path / "input.jsonl"
    gate = threading.Event()
    holder: list[InputActor] = []
    backend = HookedBackend(
        FakeBackend(log), {"after_down": {"shift": lambda: holder[0].close_gate()}}, gate=gate
    )
    actor = InputActor(backend, gate=gate)
    holder.append(actor)
    actor.start()
    with pytest.raises(Cancelled):
        actor.type_text("aG", method="keys")
    assert actor.stop(10)
    assert ops(log) == [("down", "a"), ("up", "a"), ("down", "shift"), ("up", "shift")]
    assert actor.held == []
