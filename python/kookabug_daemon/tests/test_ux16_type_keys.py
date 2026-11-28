"""UX16 B: `control.type`·`explore.step`의 `method`가 제어 그래프의 글자 입력 노드로 간다."""

from __future__ import annotations

from pathlib import Path

import pytest

from kookabug_daemon.methods.control import graph_for, split_click_type
from kookabug_daemon.methods.explore_step import (
    _input_of,  # pyright: ignore[reportPrivateUsage]
)
from kookabug_daemon.protocol import RequestFailed


def test_keys_method_in_graph() -> None:
    value = graph_for(Path("."), "control.type", {"text": "t.x", "method": "keys"}, "@game")
    assert value["nodes"]["n_input"]["in"] == {"text": "t.x", "method": "keys"}
    secret = graph_for(Path("."), "control.type", {"secret": "acc.pw", "method": "keys"}, "@game")
    assert secret["nodes"]["n_input"]["in"] == {"text": {"$secret": "acc.pw"}, "method": "keys"}
    # 기본(unicode)은 예전 그래프 그대로
    plain = graph_for(Path("."), "control.type", {"text": "a", "method": "unicode"}, "@game")
    assert plain["nodes"]["n_input"]["in"] == {"text": "a"}
    with pytest.raises(RequestFailed):
        graph_for(Path("."), "control.type", {"text": "a", "method": "scan"}, "@game")


def test_method_follows_text_in_click_type_and_step() -> None:
    both = split_click_type({"point": [1, 2], "text": "a", "method": "keys"})
    assert both is not None and both[1] == {"text": "a", "method": "keys"}
    assert _input_of({"text": "a", "method": "keys"}) == (
        "control.type",
        {"text": "a", "method": "keys"},
    )
