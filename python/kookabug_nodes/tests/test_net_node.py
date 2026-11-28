"""UX16 F2: `core.net.reachable` — 로컬 소켓으로 ok·fail."""

import json
import socket
import time

from kookabug_nodes.net import reachable
from kookabug_sdk.testing import fake_context


def test_listening_port_is_ok() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        result = reachable(fake_context(), host="127.0.0.1", port=port, timeout_ms=3000)
        # 데이터는 보내지 않는다: 받아 보면 바로 닫힌 연결이다
        conn, _ = server.accept()
        with conn:
            conn.settimeout(2)
            assert conn.recv(16) == b""
    assert (result.exit, result.kind) == ("ok", "ok")
    assert isinstance(result.outputs["elapsed_ms"], int)
    assert result.outputs["elapsed_ms"] >= 0


def test_closed_port_fails_fast() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # 바인딩만 하고 듣지 않는다 → 연결 거부
        ctx = fake_context()
        began = time.monotonic()
        result = reachable(ctx, host="127.0.0.1", port=port, timeout_ms=3000)
        took = time.monotonic() - began
    assert (result.exit, result.kind) == ("fail", "fail")
    assert result.outputs["reason"]
    assert isinstance(result.outputs["elapsed_ms"], int)
    assert took < 10  # 거부는 기한(3초)까지 기다리지 않는다 (여유 크게)
    assert ctx.log.records and ctx.log.records[0][0] == "warn"


def test_unknown_host_fails() -> None:
    result = reachable(fake_context(), host="no-such-host.invalid", port=80, timeout_ms=2000)
    assert result.exit == "fail"
    assert result.outputs["reason"]


UNROUTABLE = "10.255.255.1"
"""라우팅 안 되는 주소 (연결 시도가 응답 없이 기다린다)."""


def test_unreachable_address_stops_at_timeout() -> None:
    began = time.monotonic()
    result = reachable(fake_context(), host=UNROUTABLE, port=81, timeout_ms=600)
    took = time.monotonic() - began
    assert result.exit == "fail"
    assert took < 3  # 시간 제한 0.6초 (OS 연결 시간 제한과 무관)
    assert result.outputs["elapsed_ms"] < 3000


def test_cancel_and_run_deadline_stop_the_attempt() -> None:
    """실행 취소·실행 전체 기한(`ctx.check_cancel`이 던짐)이 오면 연결 시간 제한을 다 쓰지 않고
    그 예외로 끝난다."""
    import threading

    import pytest

    from kookabug_sdk.context import Cancelled

    ctx = fake_context()
    timer = threading.Timer(0.3, ctx.cancel)
    timer.start()
    began = time.monotonic()
    try:
        with pytest.raises(Cancelled):
            reachable(ctx, host=UNROUTABLE, port=81, timeout_ms=30000)
    finally:
        timer.cancel()
    assert time.monotonic() - began < 3


def test_timeout_ms_capped_in_catalog() -> None:
    from kb_testing.packaging import REPO_ROOT

    path = REPO_ROOT / "python/kookabug_nodes/src/kookabug_nodes/kookabug.schema.json"
    catalog = json.loads(path.read_text("utf-8"))
    [spec] = [n for n in catalog["nodes"] if n["type"] == "core.net.reachable"]
    assert spec["inputs"]["timeout_ms"]["maximum"] == 60000
