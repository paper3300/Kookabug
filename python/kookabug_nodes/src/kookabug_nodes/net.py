"""네트워크 노드: 서버가 닿는지 확인 (UX16 F2).

기한·취소 (UX16 검수 1 Mid): 이름 풀기와 연결은 `timeout_ms`(최대 60초) 안에서 끝난다 — 주소가 여럿
이어도 남은 시간을 나눠 쓰므로 전체가 시간 제한을 넘지 않는다. 기다리는 동안 `SLICE_S`마다
`ctx.check_cancel()`을 불러 실행 취소·실행 전체 기한을 따른다(그때는 그 예외로 끝난다).
"""

import contextlib
import errno
import select
import socket
import threading
import time
from typing import Annotated, Any

from kookabug_sdk import Context, Exit, Input, Result, node

MAX_TIMEOUT_MS = 60_000
SLICE_S = 0.1
"""이름 풀기·연결을 기다리는 한 조각 (그 사이마다 취소·실행 기한을 본다)."""


_PENDING = frozenset(
    {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EAGAIN, getattr(errno, "WSAEWOULDBLOCK", 10035)}
)
"""막히지 않는 연결이 아직 진행 중이라는 `connect_ex` 값."""


class _Unreachable(Exception):
    """닿지 않는다 (이유는 사람이 읽는 글)."""


def _resolve(ctx: Context, host: str, port: int, end: float) -> list[Any]:
    """이름 풀기 → TCP 주소 목록. `getaddrinfo`는 시간 제한이 없어 도우미 스레드에서 돌리고 기한이
    지나면 기다리지 않는다."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["found"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            box["error"] = exc

    worker = threading.Thread(target=run, name="net-reachable-resolve", daemon=True)
    worker.start()
    while worker.is_alive():
        left = end - time.monotonic()
        if left <= 0:
            raise _Unreachable("시간 초과 (이름 풀기)")
        worker.join(min(SLICE_S, left))
        ctx.check_cancel()
    if "error" in box:
        exc = box["error"]
        raise _Unreachable(f"이름 풀기 실패: {exc.strerror or exc}")
    found = box.get("found") or []
    if not found:
        raise _Unreachable("이름 풀기 결과가 없다")
    return found


def _connect(ctx: Context, address: Any, end: float) -> None:
    """주소 하나에 TCP 연결 (막히지 않는 연결 + 짧은 조각 기다림). 연결되면 바로 닫는다."""
    family, kind, proto, _, sockaddr = address
    with socket.socket(family, kind, proto) as sock:
        sock.setblocking(False)
        code = sock.connect_ex(sockaddr)
        if code != 0 and code not in _PENDING:
            raise _Unreachable(_strerror(code))
        while code != 0:
            left = end - time.monotonic()
            if left <= 0:
                raise _Unreachable("시간 초과")
            _, writable, failed = select.select([], [sock], [sock], min(SLICE_S, left))
            ctx.check_cancel()
            if writable or failed:
                err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if err != 0:
                    raise _Unreachable(_strerror(err))
                break
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)


def _strerror(code: int) -> str:
    try:
        return OSError(code, "").strerror or str(code)
    except Exception:
        return str(code)


@node(
    type="core.net.reachable",
    version=1,
    title="서버 닿는지 확인",
    category="net",
    exits=[
        Exit("ok", "ok", outputs=["elapsed_ms"]),
        Exit("fail", "fail", outputs=["elapsed_ms", "reason"]),
    ],
    outputs={"elapsed_ms": int, "reason": str},
)
def reachable(
    ctx: Context,
    host: str,
    port: Annotated[int, Input(minimum=1, maximum=65535)],
    timeout_ms: Annotated[int, Input(minimum=1, maximum=MAX_TIMEOUT_MS)] = 3000,
) -> Result:
    """`host:port`에 TCP 연결이 되는지 본다. 연결되면 바로 닫고 `ok`, 거부·시간 초과·이름 풀기
    실패면 `fail`(이유 `reason`). 데이터는 보내지 않는다. 걸린 시간은 `elapsed_ms`. 이름 풀기와
    연결 전체가 `timeout_ms`(최대 60초) 안이고, 실행 취소·실행 전체 기한이 오면 그때 멈춘다.

    로그인이 계속 실패할 때 게임 서버(로비·인증 서버) 상태부터 확인하는 데 쓴다 — 서버가 닿지 않으면
    테스트 실패가 아니라 환경 문제다."""
    began = time.monotonic()
    end = began + min(timeout_ms, MAX_TIMEOUT_MS) / 1000
    ctx.check_cancel()
    try:
        addresses = _resolve(ctx, host, port, end)
        connected = False
        reason = "시간 초과"
        for i, address in enumerate(addresses):
            # 주소가 여럿이면(localhost → ::1·127.0.0.1) 남은 시간을 나눠 쓴다
            left = end - time.monotonic()
            if left <= 0:
                break
            try:
                _connect(ctx, address, time.monotonic() + left / (len(addresses) - i))
            except _Unreachable as exc:
                reason = str(exc)
                continue
            connected = True
            break
        if not connected:
            raise _Unreachable(reason)
    except _Unreachable as exc:
        elapsed = int((time.monotonic() - began) * 1000)
        reason = str(exc)
        ctx.log.warn(f"{host}:{port} 연결 안 됨 ({reason}, {elapsed} ms)")
        return Result.fail(
            "fail", f"{host}:{port}에 닿지 않는다: {reason}", elapsed_ms=elapsed, reason=reason
        )
    elapsed = int((time.monotonic() - began) * 1000)
    ctx.log.info(f"{host}:{port} 연결됨 ({elapsed} ms)")
    return Result.ok("ok", elapsed_ms=elapsed)
