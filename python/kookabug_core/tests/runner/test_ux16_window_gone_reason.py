"""UX16 F1 (검수 1 Low): 실행이 `window_gone`으로 끝날 때 그 실행 중 떴던 같은 실행 파일의 낯선
프로세스를 이유에 붙인다 — runner의 `run.end` 만들기를 그대로 부른다 (실제 창 캡처 없이)."""

from __future__ import annotations

import time
from types import SimpleNamespace

from kookabug_core.runner.run import Runner, _End  # pyright: ignore[reportPrivateUsage]


def _runner(foreign: list[tuple[int, str]]) -> SimpleNamespace:
    return SimpleNamespace(
        started=time.monotonic(),
        clock=SimpleNamespace(paused_ms=0),
        pause=SimpleNamespace(intervened=False),
        _foreign=foreign,
        controller=SimpleNamespace(cancel_reason=None),
    )


def _end_event(fake: SimpleNamespace, end: _End) -> dict[str, object]:
    return Runner._run_end_event(fake, end)  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage, reportArgumentType]


def test_window_gone_reason_names_foreign_process() -> None:
    gone = _End.error("window_gone", "대상 창이 닫혔다")
    event = _end_event(_runner([(4242, "12:00:03"), (99, "12:00:09")]), gone)
    assert event["code"] == "window_gone"
    reason = str(event["reason"])
    assert reason.startswith("대상 창이 닫혔다")
    assert "PID 4242" in reason and "12:00:03" in reason and "바깥 원인일 수 있음" in reason


def test_other_endings_keep_reason() -> None:
    assert _end_event(_runner([]), _End.error("window_gone", "닫힘"))["reason"] == "닫힘"
    other = _End.error("capture_timeout", "캡처 안 됨")
    assert _end_event(_runner([(1, "00:00:01")]), other)["reason"] == "캡처 안 됨"
