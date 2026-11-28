"""UX16 B: SendInput 백엔드의 키로 글자 입력 (`tap`·`char_key`, 실제 입력 없이 바꿔 끼움).

- 글자 하나 = [shift↓, 키↓, 키↑, shift↑] SendInput 한 번 (스캔 코드)
- 일부만 들어가면 들어간 누르기를 하나씩 떼고, 그것도 못 하면 액터가 기록하고 다시 뗀다
- 자판 판단은 `VkKeyScanExW` 값(바꿔 끼움) — ctrl·alt가 필요한 글자·글자 키가 아닌 키는 거부,
  Caps Lock이 켜져 있으면 글자 shift를 뒤집는다
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from kookabug_core.inputs import InputActor
from kookabug_core.inputs.backends import TapIncomplete
from kookabug_core.inputs.keys import CharKey, KeyUnknown, us_char_key
from kookabug_platform.sendinput import SendInputBackend
from kookabug_platform.win32 import user32

UP = user32.KEYEVENTF_KEYUP


def us_scan(ch: str) -> int:
    """미국 자판 `VkKeyScanExW` 흉내."""
    key = us_char_key(ch)
    if key is None:
        return -1
    from kookabug_core.inputs.keys import key_def

    return key_def(key.name).vk | (0x100 if key.shift else 0)


class Sent:
    """`SendInput` 자리: 배치마다 (vk, 떼기?)를 남기고 `results` 차례로 넣은 개수를 돌려준다."""

    def __init__(self, results: list[int] | None = None) -> None:
        self.results = list(results or [])
        self.batches: list[list[tuple[int, bool]]] = []

    def __call__(self, inputs: Sequence[user32.INPUT]) -> int:
        self.batches.append([(item.ki.wVk, bool(item.ki.dwFlags & UP)) for item in inputs])
        return self.results.pop(0) if self.results else len(inputs)


def backend(sent: Sent, *, caps: bool = False, scan: Any = us_scan) -> SendInputBackend:
    return SendInputBackend(send=sent, scan=scan, caps=lambda: caps)


def test_line_sent_as_one_batch_per_char() -> None:
    sent = Sent()
    actor = InputActor(backend(sent)).start()
    actor.type_text("G=a!", method="keys")
    assert actor.stop(10)
    assert sent.batches == [
        [(0x10, False), (0x47, False), (0x47, True), (0x10, True)],  # G
        [(0xBB, False), (0xBB, True)],  # =
        [(0x41, False), (0x41, True)],  # a
        [(0x10, False), (0x31, False), (0x31, True), (0x10, True)],  # !
    ]


def test_char_key_layout_rules() -> None:
    b = backend(Sent())
    assert b.char_key("G") == CharKey("g", shift=True)
    assert b.char_key("_") == CharKey("-", shift=True)
    assert b.char_key(" ") == CharKey("space")
    # ctrl+alt가 필요한 글자 (예: 다른 자판의 @), 못 내는 글자, 글자 키가 아닌 가상 키
    assert backend(Sent(), scan=lambda ch: 0x632).char_key("@") is None
    assert backend(Sent(), scan=lambda ch: -1).char_key("가") is None
    assert backend(Sent(), scan=lambda ch: 0xE2).char_key("<") is None  # VK_OEM_102
    assert b.char_key("😀") is None
    # Caps Lock: 글자 키만 shift가 뒤집힌다
    caps = backend(Sent(), caps=True)
    assert caps.char_key("G") == CharKey("g") and caps.char_key("g") == CharKey("g", shift=True)
    assert caps.char_key("!") == CharKey("1", shift=True)


def test_unmappable_char_rejected_before_any_input() -> None:
    sent = Sent()
    actor = InputActor(backend(sent, scan=lambda ch: -1 if ch == "é" else us_scan(ch))).start()
    with pytest.raises(KeyUnknown, match="'é'"):
        actor.type_text("abé", method="keys")
    assert actor.stop(10)
    assert sent.batches == []


@pytest.mark.parametrize(
    ("results", "calls", "recorded"),
    [
        # 하나도 못 넣음 → 눌린 키 없음, 그대로 실패
        ([0], [4], []),
        # shift↓·G↓만 들어감 → G↑, shift↑를 하나씩 보내 되돌린다
        ([2], [4, 1, 1], []),
        # shift↓·G↓·G↑ → shift↑만 되돌림
        ([3], [4, 1], []),
        # 되돌리기(G↑)도 실패 → 액터가 G를 기록하고 실패 정리가 다시 뗀다
        ([2, 0, 1], [4, 1, 1, 1], ["input.down", "input.up"]),
    ],
    ids=["none", "downs_only", "shift_left", "undo_fails"],
)
def test_partial_send_never_leaves_shift_down(
    results: list[int], calls: list[int], recorded: list[str]
) -> None:
    sent = Sent(results)
    events: list[dict[str, Any]] = []
    actor = InputActor(backend(sent), emit=lambda e: events.append(dict(e))).start()
    try:
        with pytest.raises(OSError):
            actor.type_text("Gx", method="keys")
        assert actor.held == []
        assert [len(b) for b in sent.batches] == calls
        assert [e["event"] for e in events] == recorded
        # 보낸 모든 것을 합치면(들어간 것만) 키마다 누르기 = 떼기
        downs: dict[int, int] = {}
        for batch, took in zip(sent.batches, [*results, *[None] * 9], strict=False):
            for vk, up in batch if took is None else batch[:took]:
                downs[vk] = downs.get(vk, 0) + (-1 if up else 1)
        assert all(v == 0 for v in downs.values()), downs
    finally:
        assert actor.stop(10)


def test_tap_incomplete_reports_unreleased() -> None:
    sent = Sent([2, 0, 0])
    with pytest.raises(TapIncomplete) as caught:
        backend(sent).tap(["shift", "g"])
    assert caught.value.held == ["shift", "g"]
