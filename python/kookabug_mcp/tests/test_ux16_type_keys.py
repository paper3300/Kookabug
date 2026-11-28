"""UX16 B: `kb_input_type`·`kb_explore_step`의 `method` (처리기 단위, daemon 대역).

- `method`를 daemon에 그대로 넘기고, keys면 결과 첫 줄에 입력기 위험 한 줄
- 입력 스키마·설명에 method, `kb_input_*` 설명에 화면 지도 안내(D1)
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from kookabug_mcp.tools import KEYS_RISK, MAP_HINT, by_name, call_tool


class Link:
    """daemon 대역 (`test_ux8_tools`와 같은 꼴)."""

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


def run(link: Link, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return call_tool(link, by_name()[tool], args)  # pyright: ignore[reportArgumentType]


def step_result() -> dict[str, Any]:
    frame = {"frame_id": "f1", "width": 8, "height": 8, "dpi": 96, "client_size": [8, 8]}
    return {
        "frame": {**frame, "protected": {"reason": "secret_field", "hint": "칸"}},
        "changed": True,
        "waited_ms": 100,
        "window": "@game",
        "input": {"run_id": "r1", "verdict": "pass"},
        "identify": {"matches": [], "unknown": []},
        "new_screen": False,
        "move": None,
    }


def test_input_type_keys_passed_and_warned() -> None:
    link = Link({"control.type": {"run_id": "r1", "verdict": "pass"}})
    args = {"window": "@game", "text": "cheat.set 1", "method": "keys"}
    result = run(link, "kb_input_type", args)
    assert not result["isError"]
    assert link.calls[0] == ("control.type", args)
    first = result["content"][0]["text"].split("\n", 1)[0]
    assert first.endswith(KEYS_RISK) and "한국어 입력기" in first


def test_input_type_unicode_has_no_warning() -> None:
    link = Link({"control.type": {"run_id": "r1", "verdict": "pass"}})
    result = run(link, "kb_input_type", {"window": "@game", "text": "abc"})
    assert KEYS_RISK not in result["content"][0]["text"]
    assert "method" not in link.calls[0][1]


def test_explore_step_keys_passed_and_warned() -> None:
    link = Link({"explore.step": step_result()})
    args = {"window": "@game", "text": "G=1", "method": "keys"}
    result = run(link, "kb_explore_step", args)
    assert link.calls[0] == ("explore.step", args)
    assert KEYS_RISK in result["content"][0]["text"].split("\n", 1)[0]


def test_schemas_and_descriptions() -> None:
    for name in ("kb_input_type", "kb_explore_step"):
        tool = by_name()[name]
        validator = Draft202012Validator(tool.input_schema)
        assert validator.is_valid({"window": "@game", "text": "a", "method": "keys"})
        assert not validator.is_valid({"window": "@game", "text": "a", "method": "scan"})
        assert "method keys" in tool.description and "한국어 입력기" in tool.description
    for name in ("kb_input_click", "kb_input_key", "kb_input_type"):
        assert MAP_HINT in by_name()[name].description


def test_hangul_ime_warning_shown() -> None:
    """UX16 2라운드 B: daemon이 보내기 직전 대상 창 입력기를 한글 모드로 읽었으면 경고 한 줄."""
    warning = "대상 창 입력기가 한글 모드 — 글자가 한글로 들어갔을 수 있다. 화면 확인"
    link = Link({"control.type": {"run_id": "r1", "verdict": "pass", "warning": warning}})
    args = {"window": "@game", "text": "cheat.set 1", "method": "keys"}
    first = run(link, "kb_input_type", args)["content"][0]["text"].split("\n", 1)[0]
    assert f"경고: {warning}" in first
    step = step_result()
    step["input"] = {"run_id": "r1", "verdict": "pass", "warning": warning}
    link = Link({"explore.step": step})
    result = run(link, "kb_explore_step", {"window": "@game", "text": "G=1", "method": "keys"})
    assert warning in result["content"][0]["text"].split("\n", 1)[0]
