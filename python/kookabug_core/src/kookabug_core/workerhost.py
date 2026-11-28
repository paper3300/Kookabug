"""runner 쪽 워커: 띄우기·hello·원격 노드 실행·`ctx` 대리·취소·죽음 감지 (구현 계획 M0b 2.5).

    worker = WorkerProcess.start(modules=[...], files_root=..., registry=registry, emit=..., ...)
    invoker = RoutingInvoker(WorkerInvoker(worker))       # core 노드는 같은 프로세스
    ... Executor(registry, invoker=invoker).run(program) ...
    worker.shutdown()

- 시작: 파이프를 만들고 워커(`python -m kookabug_sdk.worker`)를 띄워 `worker.hello`. hello 기한을
  넘기면 `worker_start_timeout`, hello 전에 죽으면 `worker_died`, 프로토콜이 다르면
  `protocol_version`. 기다리는 동안에도 취소·전체 기한(`check`)을 본다
- 등록: hello가 준 노드 스키마를 원격 노드(`NodeDef.function = None`)로 레지스트리에 넣는다.
  runner는 플러그인 코드를 import하지 않는다
- 실행(`WorkerInvoker`): `node.invoke`를 보내고 응답을 기다리는 동안 **같은 스레드**(runner 주
  스레드)가 워커의 `ctx` 요청을 처리한다(`CtxServer`). 실행 상태(프레임 변수·이벤트)를 한
  스레드만 고친다. `ctx` 요청은 그 노드의 `pure`·`effects`로 다시 검사하고, 결과는 레지스트리
  선언으로 다시 대조한다 — 워커를 믿지 않는다
- 취소(`WorkerProcess.cancel`): `cancel` 알림을 송신 큐에 넣고 유예 타이머를 건다. 유예 시각에
  노드가 아직 끝나지 않았으면 워커를 끝낸다. 알림이 실제로 보내졌는지와 무관하다(송신이 막혀도
  타이머는 돈다)
- 죽음: 실행 중 워커가 끝나거나 연결이 끊기면 그 스텝은 `error`/`worker_died`(종료 코드). 다시
  띄우지 않는다
- 이벤트: `worker.start{pid}`, `worker.exit{pid, exit_code, reason}`를 `emit`으로 (한 번씩)
"""

from __future__ import annotations

import contextlib
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, Literal, NoReturn, cast

from kookabug_core.engine.cancel import DeadlineExceeded
from kookabug_core.engine.errors import EngineError
from kookabug_core.ir import Node
from kookabug_core.registry import (
    MISSING,
    DynamicExitsDecl,
    ExitDecl,
    NodeDef,
    Registry,
    RegistryError,
)
from kookabug_core.win.job import Job
from kookabug_core.win.process import ProcessId, identify, resume_suspended, spawn
from kookabug_sdk import NodeContractError, Result
from kookabug_sdk.codec import CodecError, decode, decode_message, encode
from kookabug_sdk.context import (
    Cancelled,
    Context,
    ContextViolation,
    Deadline,
    EffectContext,
    GuardedContext,
)
from kookabug_sdk.errors import ObservationTimeout, StaleObservation
from kookabug_sdk.pipe import PipeConnection, PipeListener, new_key, new_pipe_name
from kookabug_sdk.pure import PureContext
from kookabug_sdk.rpc import (
    CANCELLED,
    CONTEXT_VIOLATION,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    NODE_CONTRACT,
    NODE_ERROR,
    OBSERVATION_TIMEOUT,
    PROTOCOL_VERSION,
    STALE_OBSERVATION,
    Call,
    Incoming,
    PeerLost,
    RpcError,
    RpcPeer,
)
from kookabug_sdk.types import (
    Image,
    Match,
    Point,
    ProcessRef,
    Rect,
    Secret,
    SecretMessage,
    Target,
    WindowRef,
)
from kookabug_sdk.worker import ENV_KEY, ENV_PIPE, PROTOCOL

__all__ = [
    "DEFAULT_CANCEL_GRACE_MS",
    "DEFAULT_START_TIMEOUT_MS",
    "PROTOCOL",
    "CtxServer",
    "ExitReason",
    "WorkerInvoker",
    "WorkerProcess",
    "WorkerStartError",
    "check_remote_result",
]

DEFAULT_START_TIMEOUT_MS: Final = 30_000
"""`run.worker_start_timeout_ms` 기본값."""
DEFAULT_CANCEL_GRACE_MS: Final = 2_000
"""`run.worker_cancel_grace_ms` 기본값."""
DEFAULT_SHUTDOWN_GRACE_MS: Final = 2_000
KILLED_EXIT_CODE: Final = 1
"""runner가 워커를 끝낼 때 주는 종료 코드 (`TerminateProcess`)."""
_POLL_S: Final = 0.02
_EXIT_WAIT_S: Final = 5.0

type ExitReason = Literal[
    "shutdown", "killed_after_grace", "unexpected", "start_timeout", "start_failed", "cancelled"
]
type Emit = Callable[[dict[str, Any]], None]
type StartErrorCode = Literal[
    "worker_start_timeout",
    "worker_died",
    "protocol_version",
    "worker_start_failed",
    "plugin_schema_mismatch",
    "plugin_permission_exceeded",
]
type HelloCheck = Callable[[list[dict[str, Any]]], tuple[StartErrorCode, str] | None]
WORKER_MODULE: Final = "kookabug_sdk.worker"


class WorkerStartError(Exception):
    """워커를 쓸 수 없다 (hello 기한 초과·hello 전 사망·프로토콜 불일치·플러그인 등록 실패).
    runner는 이 `code`로 실행을 `error`로 끝낸다."""

    def __init__(self, code: StartErrorCode, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code: StartErrorCode = code
        self.message = message


# ---------------------------------------------------------------- 프로세스


class WorkerProcess:
    """워커 프로세스 하나 (환경마다 하나, M6 D8). `start()`로 만든다.

    워커는 멈춘 채 띄워 **워커 전용 Job**(실행 Job 안에 중첩, `KILL_ON_JOB_CLOSE`)에 넣은 뒤 이어
    돌린다. venv의 `python.exe`는 런처라 실제 인터프리터가 자식이다 — 끝내기는 그 Job을 끝내므로
    hello 전(import 중 멈춤)이어도 런처·실제 인터프리터가 함께 끝난다. hello의 `pid`(실제
    인터프리터)는 기록용(`hello_pid`)이다."""

    def __init__(
        self,
        proc: subprocess.Popen[bytes],
        *,
        emit: Emit,
        cancel_grace_ms: int,
        job: Job | None = None,
    ) -> None:
        self.proc = proc
        self.ident: ProcessId | None = identify(proc.pid)
        self.peer: RpcPeer | None = None
        self.plugins: list[dict[str, Any]] = []
        self.hello_pid: int | None = None
        self._job = job
        self._job_lock = threading.Lock()
        self._emit = emit
        self._cancel_grace_ms = cancel_grace_ms
        self._lock = threading.Lock()
        self._busy = False
        self._invokes = 0
        self._cancel_at: float | None = None
        self._exit_reason: ExitReason | None = None
        self._exit_emitted = False
        self._exit_lock = threading.Lock()  # `worker.exit` 차지·기록을 한 번에 (`_exited`)
        self._timer: threading.Timer | None = None

    @property
    def pid(self) -> int:
        return self.proc.pid

    @classmethod
    def start(
        cls,
        *,
        modules: Sequence[str],
        files_root: Path,
        log_dir: Path,
        run_id: str,
        workspace_id: str,
        registry: Registry,
        emit: Emit,
        check: Callable[[], None],
        start_timeout_ms: int = DEFAULT_START_TIMEOUT_MS,
        cancel_grace_ms: int = DEFAULT_CANCEL_GRACE_MS,
        env: Mapping[str, str] | None = None,
        protocol: int = PROTOCOL,
        trace: Callable[[str, bytes], None] | None = None,
        python: Sequence[str | os.PathLike[str]] | None = None,
        log_name: str = "worker",
        check_hello: HelloCheck | None = None,
    ) -> WorkerProcess:
        """워커를 띄우고 hello한 뒤 원격 노드를 `registry`에 등록한다.

        `check()`는 취소·전체 기한을 보고 `Cancelled`를 던지는 함수다(기다리는 동안 계속 부른다).
        실패하면 워커를 끝내고(`worker.exit`) `WorkerStartError`, 취소면 그 `Cancelled`를 던진다.
        `trace(방향, 프레임 본문)`은 주고받는 RPC 메시지를 본다(검사용).
        `python`: 워커 인터프리터와 그 옵션 (기본 이 프로세스의 인터프리터 — 개발 모듈. 설치
        플러그인은 `<환경>\\Scripts\\python.exe -I`). `check_hello(plugins)`: 등록 전에 hello를
        대조한다(설치 플러그인 — 잠금의 digest·permissions). 틀리면 그 코드로 실패한다.
        """
        deadline = time.monotonic() + start_timeout_ms / 1000
        key = new_key()
        listener = PipeListener(new_pipe_name("worker"))
        child_env = dict(os.environ if env is None else env)
        child_env[ENV_PIPE] = listener.name
        child_env[ENV_KEY] = key.hex()
        command = [*(python or (sys.executable,)), "-m", WORKER_MODULE]
        try:
            job = Job.create()
        except BaseException:
            listener.close()
            raise
        try:
            proc = spawn(
                command,
                stdout=log_dir / f"{log_name}.stdout.log",
                stderr=log_dir / f"{log_name}.stderr.log",
                env=child_env,
                suspended=True,
            )
        except BaseException:
            listener.close()
            job.close()
            raise
        try:
            # 멈춘 채 워커 Job에 넣고 이어 돌린다: 런처가 띄우는 실제 인터프리터도 처음부터 Job 안
            job.assign(proc.pid)
            resume_suspended(proc.pid)
        except BaseException:
            listener.close()
            with contextlib.suppress(OSError):
                proc.kill()
            job.close()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(_EXIT_WAIT_S)
            raise
        worker = cls(proc, emit=emit, cancel_grace_ms=cancel_grace_ms, job=job)
        emit({"event": "worker.start", "pid": proc.pid})
        try:
            worker._connect(listener, key, deadline, check, trace)
            worker._hello(
                {
                    "protocol": protocol,
                    "modules": list(modules),
                    "run_id": run_id,
                    "workspace_id": workspace_id,
                    "files_root": str(files_root),
                },
                deadline,
                check,
            )
            if check_hello is not None and (refused := check_hello(worker.plugins)) is not None:
                worker._fail(refused[0], "start_failed", refused[1])
            worker._register(registry)
        except BaseException:
            listener.close()
            if worker.proc.poll() is None:
                # 어떤 실패로 끝나든(KeyboardInterrupt 등) 살아 있는 워커를 남기지 않는다
                worker.kill("start_failed")
            raise
        return worker

    # ------------------------------------------------------------ 시작

    def _connect(
        self,
        listener: PipeListener,
        key: bytes,
        deadline: float,
        check: Callable[[], None],
        trace: Callable[[str, bytes], None] | None,
    ) -> None:
        accepted: list[Any] = []
        ready = threading.Event()

        def accept() -> None:
            try:
                accepted.append(listener.accept(key, timeout=max(0.0, deadline - time.monotonic())))
            except BaseException as exc:
                accepted.append(exc)
            finally:
                ready.set()

        thread = threading.Thread(target=accept, name="worker-accept", daemon=True)
        thread.start()
        try:
            self._wait_start(ready, deadline, check, "연결")
        finally:
            if not ready.is_set():
                listener.close()  # accept를 끊는다
            thread.join(_EXIT_WAIT_S)
        result = accepted[0] if accepted else None
        if not isinstance(result, PipeConnection):
            # 기한 안에 붙었지만 인증이 실패한 경우 등: 워커를 쓸 수 없다
            if self.proc.poll() is not None:
                self._fail_died()
            self._fail("worker_start_failed", "start_failed", f"워커 연결 실패: {result!r}")
        self.peer = RpcPeer(result, name="runner-worker", trace=trace).start()

    def _hello(self, params: dict[str, Any], deadline: float, check: Callable[[], None]) -> None:
        assert self.peer is not None
        try:
            call = self.peer.request("worker.hello", params)
        except PeerLost:
            self._fail_died()
        done = threading.Event()
        call.add_done_callback(lambda _: done.set())
        self._wait_start(done, deadline, check, "hello")
        try:
            reply: Any = call.result()
        except PeerLost:
            self._fail_died()
        except RpcError as exc:
            if exc.code == PROTOCOL_VERSION:
                self._fail("protocol_version", "start_failed", exc.message)
            self._fail("worker_start_failed", "start_failed", exc.message)
        if not isinstance(reply, dict) or reply.get("protocol") != PROTOCOL:  # pyright: ignore[reportUnknownMemberType]
            got: Any = reply.get("protocol") if isinstance(reply, dict) else reply  # pyright: ignore[reportUnknownMemberType]
            self._fail("protocol_version", "start_failed", f"워커 프로토콜 {got!r} ≠ {PROTOCOL}")
        plugins: Any = reply.get("plugins")  # pyright: ignore[reportUnknownMemberType]
        if not isinstance(plugins, list) or not all(isinstance(p, dict) for p in plugins):  # pyright: ignore[reportUnknownVariableType]
            self._fail("worker_start_failed", "start_failed", "hello의 plugins가 목록이 아니다")
        self.plugins = list(plugins)  # pyright: ignore[reportUnknownArgumentType]
        pid: Any = reply.get("pid")  # pyright: ignore[reportUnknownMemberType]
        self.hello_pid = pid if isinstance(pid, int) and not isinstance(pid, bool) else None

    def _register(self, registry: Registry) -> None:
        try:
            for plugin in self.plugins:
                schema = plugin.get("schema")
                if not isinstance(schema, dict):
                    raise RegistryError(f"플러그인 {plugin.get('id')!r}에 노드 스키마가 없다")
                registry.add_remote(schema)  # pyright: ignore[reportUnknownArgumentType]
        except RegistryError as exc:
            self._fail("worker_start_failed", "start_failed", f"원격 노드 등록 실패: {exc}")

    def _wait_start(
        self, done: threading.Event, deadline: float, check: Callable[[], None], what: str
    ) -> None:
        while not done.wait(_POLL_S):
            if self.proc.poll() is not None:
                if done.is_set():
                    return
                self._fail_died()
            try:
                check()
            except Cancelled:
                self.kill("cancelled")
                raise
            if time.monotonic() >= deadline:
                message = f"워커 {what}이(가) 기한 안에 끝나지 않았다"
                self._fail("worker_start_timeout", "start_timeout", message)

    def _fail(self, code: StartErrorCode, reason: ExitReason, message: str) -> NoReturn:
        self.kill(reason)
        raise WorkerStartError(code, message)

    def _fail_died(self) -> NoReturn:
        """hello 전에 연결을 잃었다. 연결 상실은 종료의 증거가 아니므로 프로세스로 판정한다:
        끝났으면 `worker_died`, 아직 살아 있으면 끝내고(종료를 확인한 뒤 `worker.exit`)
        `worker_start_failed`."""
        exit_code = self._wait_exit()
        if exit_code is None:
            self.kill("start_failed")
            raise WorkerStartError(
                "worker_start_failed", "hello 전에 워커와의 연결이 끊겼다 (프로세스는 살아 있었다)"
            )
        self._exited("unexpected", exit_code)
        raise WorkerStartError("worker_died", f"워커가 hello 전에 끝났다 (종료 코드 {exit_code})")

    # ------------------------------------------------------------ 실행

    def next_invoke(self) -> int:
        """새 실행 번호 (이 워커 안에서 1부터, 겹치지 않는다). 워커의 `ctx` 요청은 이 번호를 싣고,
        runner는 지금 기다리는 실행의 번호와 다른 요청을 처리하지 않는다."""
        with self._lock:
            self._invokes += 1
            return self._invokes

    def request(self, params: dict[str, Any]) -> Call:
        """`node.invoke`를 보낸다. 연결을 잃었으면 `PeerLost`."""
        if self.peer is None:
            raise PeerLost("워커와 연결되지 않았다")
        return self.peer.request("node.invoke", params)

    def set_busy(self, busy: bool) -> None:
        with self._lock:
            self._busy = busy

    def cancel(self) -> None:
        """취소: `cancel` 알림(송신 큐) + 유예 타이머. 여러 번 불러도 한 번만 한다.

        유예 시각에 노드가 아직 끝나지 않았으면 워커를 끝낸다(알림이 보내졌는지와 무관)."""
        with self._lock:
            if self._cancel_at is not None:
                return
            self._cancel_at = time.monotonic()
            timer = threading.Timer(self._cancel_grace_ms / 1000, self._grace_expired)
            timer.daemon = True
            self._timer = timer
        timer.start()
        if self.peer is not None:
            with contextlib.suppress(PeerLost):
                self.peer.notify("cancel", {})

    @property
    def cancel_requested(self) -> bool:
        return self._cancel_at is not None

    def _grace_expired(self) -> None:
        with self._lock:
            busy = self._busy
        if busy and self.proc.poll() is None:
            self.kill("killed_after_grace")

    def kill(self, reason: ExitReason) -> None:
        """워커를 끝내고(워커 Job — 런처와 실제 인터프리터 모두) `worker.exit`를 남긴다."""
        with self._lock:
            if self._exit_reason is None:
                self._exit_reason = reason  # 먼저 정한 사유가 남는다 (죽음과 겹쳐도)
        self._terminate()
        self._exited(reason, self._wait_exit())
        self.close_job()
        if self.peer is not None:
            self.peer.close()

    def _terminate(self) -> None:
        """워커 Job을 끝내고 Job이 빌 때까지(최대 `_EXIT_WAIT_S`) 기다린다 — 끝내기는 비동기라
        돌아온 뒤에는 런처·실제 인터프리터가 모두 끝나 있게."""
        with self._job_lock:
            job = self._job
            if job is not None:
                with contextlib.suppress(OSError):
                    job.terminate(KILLED_EXIT_CODE)
                deadline = time.monotonic() + _EXIT_WAIT_S
                with contextlib.suppress(OSError):
                    while job.process_ids() and time.monotonic() < deadline:
                        time.sleep(_POLL_S)
        with contextlib.suppress(OSError):
            self.proc.kill()

    def close_job(self) -> None:
        """워커 Job 핸들을 닫는다 (`KILL_ON_JOB_CLOSE`: 남은 자손도 끝난다). 여러 번 불러도 된다."""
        with self._job_lock:
            job, self._job = self._job, None
        if job is not None:
            job.close()

    @property
    def job(self) -> Job | None:
        return self._job

    def _wait_exit(self) -> int | None:
        try:
            return self.proc.wait(_EXIT_WAIT_S)
        except subprocess.TimeoutExpired:
            return None

    def _exited(self, reason: ExitReason, exit_code: int | None) -> None:
        """`worker.exit`는 한 번만. 먼저 기록된 사유가 이긴다.

        어느 호출이든 기록이 끝난 뒤에 돌아간다: 유예 타이머가 먼저 차지하고 아직 쓰지 못했을 때
        주 스레드의 `shutdown`이 먼저 돌아가 `run.end`를 쓰면 늦은 `worker.exit`가 버려진다."""
        with self._exit_lock:
            with self._lock:
                if self._exit_reason is not None and self._exit_reason != reason:
                    reason = self._exit_reason
                emitted = self._exit_emitted
                self._exit_emitted = True
                self._exit_reason = reason
            if emitted:
                return
            event: dict[str, Any] = {"event": "worker.exit", "pid": self.proc.pid, "reason": reason}
            if exit_code is not None:
                event["exit_code"] = exit_code
            self._emit(event)

    def died(self) -> EngineError:
        """실행 중 연결을 잃었다: 종료를 기다려 `worker.exit`를 남기고 스텝 오류를 만든다."""
        exit_code = self._wait_exit()
        if exit_code is None:
            # 연결만 끊긴 채 살아 있다: 더 쓸 수 없으므로 끝낸다
            self.kill("unexpected")
            exit_code = self.proc.poll()
        self._exited("unexpected", exit_code)
        self.close_job()
        if self._exit_reason == "killed_after_grace":
            return EngineError(
                "worker_died", f"워커가 취소 유예를 넘겨 끝났다 (종료 코드 {exit_code})"
            )
        return EngineError("worker_died", f"워커 프로세스가 끝났다 (종료 코드 {exit_code})")

    @property
    def exit_reason(self) -> ExitReason | None:
        return self._exit_reason

    def shutdown(
        self,
        grace_ms: int = DEFAULT_SHUTDOWN_GRACE_MS,
        *,
        cutoff: Callable[[], float] | None = None,
    ) -> None:
        """마무리: `worker.shutdown`을 보내고 유예 안에 끝나기를 기다린다. 넘기면 끝낸다.

        `cutoff`(단조 시각을 주는 함수)를 주면 그 시각에서도 기다림을 끝낸다. 기다리는 동안
        `_POLL_S`마다 다시 읽으므로 더 이른 시각이 알려지면 바로 줄어든다 (runner 마무리가 하드
        종료 기한 안에 기록을 끝내게)."""
        with self._lock:
            timer = self._timer
        if timer is not None:
            timer.cancel()
        if self.proc.poll() is not None:
            self._exited("unexpected", self._wait_exit())
            self.close_job()
            return
        if self.peer is not None:
            with contextlib.suppress(PeerLost):
                self.peer.request("worker.shutdown")
        end = time.monotonic() + grace_ms / 1000
        while True:
            limit = end if cutoff is None else min(end, cutoff())
            left = limit - time.monotonic()
            if left <= 0:
                self.kill("killed_after_grace")
                return
            try:
                exit_code = self.proc.wait(left if cutoff is None else min(left, _POLL_S))
            except subprocess.TimeoutExpired:
                continue
            break
        self._exited("shutdown", exit_code)
        self.close_job()
        if self.peer is not None:
            self.peer.close()


# ---------------------------------------------------------------- 결과 대조


def check_remote_result(nodedef: NodeDef, result: Result, config: Mapping[str, Any]) -> Result:
    """워커가 준 결과를 레지스트리 선언으로 다시 대조한다 (SDK `NodeFunction.check_result`와 같은
    규칙). nullable 출력을 빠뜨렸으면 None으로 채운 결과를 돌려준다."""
    name = nodedef.type
    if nodedef.pure:
        if result.exit is not None or result.kind is not None:
            raise NodeContractError(f"{name}: 순수 노드는 출구 없이 출력만 준다")
        return Result(None, None, _check_outputs(nodedef, dict(result.outputs), None))
    if not isinstance(result.exit, str) or result.kind not in ("ok", "fail"):
        raise NodeContractError(f"{name}: exec 노드는 Result.ok/fail을 반환한다")
    exit = _find_exit(nodedef, result.exit, config)
    if exit.kind != result.kind:
        raise NodeContractError(
            f"{name}: 출구 '{exit.name}'은(는) {exit.kind} 출구다 (Result.{result.kind}로 반환함)"
        )
    outputs = _check_outputs(nodedef, dict(result.outputs), exit)
    return Result(result.exit, result.kind, outputs, result.message)


def _find_exit(nodedef: NodeDef, name: str, config: Mapping[str, Any]) -> ExitDecl:
    exits = nodedef.exits
    found: ExitDecl | None = None
    if isinstance(exits, tuple):
        found = next((e for e in exits if e.name == name), None)
    elif isinstance(exits, DynamicExitsDecl):
        found = next((e for e in exits.extra if e.name == name), None)
        dynamic = config.get(exits.from_config)
        if found is None and isinstance(dynamic, list) and name in dynamic:
            found = ExitDecl(name, exits.kind, exits.outputs)
    if found is None:
        raise NodeContractError(f"{nodedef.type}: 선언하지 않은 출구 '{name}'")
    return found


def _check_outputs(
    nodedef: NodeDef, outputs: dict[str, Any], exit: ExitDecl | None
) -> dict[str, Any]:
    if isinstance(nodedef.outputs, str):
        return outputs
    declared = {p.name: p for p in nodedef.outputs}
    allowed = declared.keys() if exit is None else set(exit.outputs)
    where = "" if exit is None else f" (출구 '{exit.name}')"
    for name in outputs:
        if name not in declared:
            raise NodeContractError(f"{nodedef.type}: 선언하지 않은 출력 '{name}'")
        if name not in allowed:
            raise NodeContractError(
                f"{nodedef.type}: 출력 '{name}'은(는) 이 출구가 주지 않는다{where}"
            )
    for name in allowed:
        if name in outputs:
            continue
        if not declared[name].nullable:
            raise NodeContractError(f"{nodedef.type}: 출력 '{name}'이(가) 빠졌다{where}")
        outputs[name] = None
    return outputs


# ---------------------------------------------------------------- ctx 대리


class _BadParams(Exception):
    pass


class _UnknownMethod(Exception):
    pass


_LOG_LEVELS: Final = frozenset({"debug", "info", "warn", "error"})


def _kind(exc: BaseException) -> dict[str, Any]:
    """오류 응답의 `data`: 예외 이름 (워커가 같은 종류로 다시 던진다)."""
    return {"type": type(exc).__name__}


def _param[T](params: Mapping[str, Any], name: str, kind: type[T]) -> T:
    value = params.get(name, MISSING)
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is not bool):
        raise _BadParams(f"'{name}'은(는) {kind.__name__}이어야 한다")
    return value


def _optional(params: Mapping[str, Any], name: str) -> str | None:
    value = params.get(name)
    if value is not None and not isinstance(value, str):
        raise _BadParams(f"'{name}'은(는) 문자열 또는 null이어야 한다")
    return value


def _window(params: Mapping[str, Any]) -> WindowRef:
    return _decoded(params, "window", (WindowRef,))


def _decoded[T](params: Mapping[str, Any], name: str, kinds: tuple[type[T], ...]) -> T:
    try:
        value = decode(params.get(name))
    except CodecError as exc:
        raise _BadParams(f"'{name}': {exc}") from exc
    if not isinstance(value, kinds):
        raise _BadParams(f"'{name}'의 값 종류가 틀렸다: {type(value).__name__}")
    return value


class CtxServer:
    """노드 하나를 실행하는 동안 워커의 `ctx` 요청을 처리한다.

    실행 ctx를 그 노드의 선언으로 다시 감싸(순수 → `PureContext`, exec → 선언한 효과만) 같은 API를
    부른다. 그래서 워커가 SDK 제한을 건너뛰어도 runner가 막고, 막힌 호출은 `violations`에 남는다.

    요청은 `invoke`(이 실행의 번호)가 같아야 처리한다. 끝난 실행의 ctx 요청(노드가 보관해 둔 이전
    ctx, 늦게 온 요청, 재시도 앞 시도의 요청)은 이 노드의 선언·기록 정책으로 처리하지 않고
    거부한다. 순수 노드는 소비 스텝 ID를 같이 쓰므로 스텝이 아니라 실행 번호로 가른다.
    """

    def __init__(self, nodedef: NodeDef, ctx: Context, invoke: int) -> None:
        self.invoke = invoke
        self.ctx: GuardedContext = (
            PureContext(ctx) if nodedef.pure else EffectContext(ctx, nodedef.effects)
        )
        self.stale: StaleObservation | None = None
        """이 실행의 입력이 재검증으로 거부됐다 (노드가 삼켜도 처리되지 않은 fail)."""
        self.engine_codes: set[str] = set()
        """이 실행의 ctx 요청이 낸 실행기 오류 코드 (`frame_expired`·`window_gone` 등)."""

    @property
    def violations(self) -> list[ContextViolation]:
        return self.ctx.violations

    @staticmethod
    def reject_stale(peer: RpcPeer, request: Incoming) -> None:
        """지금 기다리는 실행의 것이 아닌 `ctx` 요청을 처리하지 않고 거부한다."""
        if request.is_notification:
            return
        message = f"끝났거나 다른 노드 실행(invoke {request.params.get('invoke')!r})의 ctx 요청이다"
        with contextlib.suppress(PeerLost):
            peer.respond_error(request, CONTEXT_VIOLATION, message, {"type": "ContextViolation"})

    def handle(self, peer: RpcPeer, request: Incoming) -> None:
        """요청 하나를 처리하고 응답한다. 응답을 보낼 수 없으면(워커가 죽음) 조용히 넘어간다 —
        기다리던 `node.invoke`가 `PeerLost`로 끝난다."""
        if request.is_notification:
            return
        invoke = request.params.get("invoke")
        if isinstance(invoke, bool) or invoke != self.invoke:
            self.reject_stale(peer, request)
            return
        with contextlib.suppress(PeerLost):
            try:
                result = self._call(request.method, request.params)
            except Cancelled as exc:
                peer.respond_error(request, CANCELLED, str(exc) or "실행이 취소됐다")
                return
            except StaleObservation as exc:
                message = str(exc) or "관측 뒤 창이 바뀌어 입력하지 않았다"
                peer.respond_error(request, STALE_OBSERVATION, message, _kind(exc))
                return
            except ObservationTimeout as exc:
                message = str(exc) or "노드 기한 안에 관측이 끝나지 않았다"
                peer.respond_error(request, OBSERVATION_TIMEOUT, message, _kind(exc))
                return
            except ContextViolation as exc:
                peer.respond_error(request, CONTEXT_VIOLATION, str(exc), _kind(exc))
                return
            except EngineError as exc:
                data = {"type": "EngineError", "code": exc.code}
                peer.respond_error(request, NODE_ERROR, f"{exc.code}: {exc.message}", data)
                return
            except _UnknownMethod as exc:
                peer.respond_error(request, METHOD_NOT_FOUND, str(exc))
                return
            except _BadParams as exc:
                peer.respond_error(request, INVALID_PARAMS, f"{request.method}: {exc}")
                return
            except Exception as exc:
                peer.respond_error(request, NODE_ERROR, str(exc) or type(exc).__name__, _kind(exc))
                return
            try:
                peer.respond(request, result)
            except (TypeError, ValueError) as exc:  # JSON으로 보낼 수 없는 값
                peer.respond_error(request, NODE_ERROR, f"결과를 보낼 수 없다: {exc}", _kind(exc))

    def _deadline(self, params: Mapping[str, Any]) -> Deadline | None:
        """관측 요청의 노드 기한 남은 시간 → runner 시계의 기한 (없으면 노드 기한 없음)."""
        if "deadline_ms" not in params:
            return None
        ms = _param(params, "deadline_ms", int)
        if ms < 0:
            raise _BadParams("'deadline_ms'는 0 이상이다")
        return self.ctx.deadline(ms)

    def _call(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return self._dispatch(method, params)
        except StaleObservation as exc:
            self.stale = exc
            raise
        except EngineError as exc:
            # 노드가 이 오류를 잡지 않고 끝나면 그 코드로 (워커가 보낸 코드는 이것과 맞을 때만
            # 믿는다)
            self.engine_codes.add(exc.code)
            raise

    def _dispatch(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        ctx = self.ctx
        match method:
            case "ctx.capture":
                region = _decoded(params, "region", (Rect, type(None)))
                return {"image": encode(ctx.capture(region, deadline=self._deadline(params)))}
            case "ctx.vision.find":
                image = _decoded(params, "image", (Image,))
                target = _decoded(params, "target", (Target,))
                region = _decoded(params, "region", (Rect, type(None)))
                found = ctx.vision.find(
                    image, target, region=region, deadline=self._deadline(params)
                )
                return {"match": encode(found)}
            case "ctx.vision.diff":
                a = _decoded(params, "a", (Image,))
                b = _decoded(params, "b", (Image,))
                region = _decoded(params, "region", (Rect, type(None)))
                return {"value": ctx.vision.diff(a, b, region=region)}
            case "ctx.ocr.read":
                image = _decoded(params, "image", (Image,))
                region = _decoded(params, "region", (Rect, type(None)))
                result = ctx.ocr.read(
                    image,
                    region=region,
                    sensitive=_param(params, "sensitive", bool),
                    deadline=self._deadline(params),
                )
                return {"result": encode(result)}
            case "ctx.windows.find":
                found = ctx.windows.find(
                    _optional(params, "title"),
                    _optional(params, "process_name"),
                    owned=_param(params, "owned", bool),
                )
                return {"window": encode(found)}
            case "ctx.windows.info":
                return {"info": encode(ctx.windows.info(_window(params)))}
            case "ctx.windows.set_client_size":
                ok = ctx.windows.set_client_size(
                    _window(params), _param(params, "width", int), _param(params, "height", int)
                )
                return {"ok": ok}
            case "ctx.windows.activate":
                ctx.windows.activate(_window(params))
                return {}
            case "ctx.process.launch":
                args = params.get("args", [])
                if not isinstance(args, list) or not all(isinstance(a, str) for a in args):  # pyright: ignore[reportUnknownVariableType]
                    raise _BadParams("'args'는 문자열 목록이다")
                multiple = params.get("allow_multiple", False)
                if not isinstance(multiple, bool):
                    raise _BadParams("'allow_multiple'은 참·거짓이다")
                launched = ctx.process.launch(
                    _param(params, "path", str),
                    list(cast(list[str], args)),
                    _optional(params, "cwd"),
                    allow_multiple=multiple,
                )
                return {"process": encode(launched)}
            case "ctx.process.close":
                process = _decoded(params, "process", (ProcessRef,))
                closed = ctx.process.close(process, _param(params, "force_after_ms", int))
                return {"closed": closed}
            case "ctx.process.find_window":
                process = _decoded(params, "process", (ProcessRef,))
                found = ctx.process.find_window(
                    process, _optional(params, "title"), deadline=self._deadline(params)
                )
                return {"window": encode(found)}
            case "ctx.set_window":
                ctx.set_window(_window(params))
                return {}
            case "ctx.input.drag":
                ctx.input.drag(
                    _decoded(params, "start", (Point, Rect, Match)),
                    _decoded(params, "end", (Point, Rect, Match)),
                    duration_ms=_param(params, "duration_ms", int),
                    button=_param(params, "button", str),
                )
                return {}
            case "ctx.input.scroll":
                ctx.input.scroll(
                    _decoded(params, "at", (Point, Rect, Match)), _param(params, "amount", int)
                )
                return {}
            case _:
                return self._call_m0(method, params)

    def _call_m0(self, method: str, params: Mapping[str, Any]) -> dict[str, Any]:
        ctx = self.ctx
        match method:
            case "ctx.log":
                level = _param(params, "level", str)
                if level not in _LOG_LEVELS:
                    raise _BadParams(f"모르는 level {level!r}")
                try:
                    message = decode_message(params.get("message"))
                except CodecError as exc:
                    raise _BadParams(f"'message': {exc}") from exc
                if message is None:
                    raise _BadParams("'message'가 없다")
                getattr(ctx.log, level)(message)
                return {}
            case "ctx.vars.get":
                name = _param(params, "name", str)
                found = ctx.vars.has(name)
                return {"found": found, "value": encode(ctx.vars.get(name) if found else None)}
            case "ctx.vars.set":
                value = _decoded(params, "value", (object,))
                ctx.vars.set(_param(params, "name", str), value)
                return {}
            case "ctx.artifacts.save":
                image = _decoded(params, "image", (Image,))
                return {"path": ctx.artifacts.save(image, _param(params, "name", str))}
            case "ctx.input.click":
                at = _decoded(params, "at", (Point, Rect, Match))
                count = _param(params, "count", int) if "count" in params else 1
                ctx.input.click(at, button=_param(params, "button", str), count=count)
                return {}
            case "ctx.input.key":
                hold_ms = _param(params, "hold_ms", int) if "hold_ms" in params else 0
                ctx.input.key(_param(params, "key", str), hold_ms=hold_ms)
                return {}
            case "ctx.input.type_text":
                text = _decoded(params, "text", (str, Secret))
                method = _param(params, "method", str) if "method" in params else "unicode"
                if method not in ("unicode", "keys"):
                    raise _BadParams("'method'는 unicode·keys 중 하나다")
                if method == "unicode":
                    ctx.input.type_text(text)
                else:
                    ctx.input.type_text(text, method=method)
                return {}
            case "ctx.setting":
                return {"value": encode(ctx.setting(_param(params, "key", str)))}
            case _:
                raise _UnknownMethod(f"모르는 ctx 메서드 {method}")


# ---------------------------------------------------------------- 실행 경계


# 응답 도착을 `incoming` 대기에서 바로 알아채기 위한 표지 (처리하지 않고 버린다)
_WAKE: Final = Incoming("$wake")


class WorkerInvoker:
    """원격 노드를 워커에서 실행한다 (`NodeInvoker`). runner 주 스레드가 부른다."""

    def __init__(self, worker: WorkerProcess) -> None:
        self.worker = worker

    def invoke(
        self, nodedef: NodeDef, node: Node, ctx: Context, inputs: Mapping[str, Any]
    ) -> Result:
        worker = self.worker
        invoke = worker.next_invoke()
        server = CtxServer(nodedef, ctx, invoke)
        config = dict(ctx.config)
        try:
            params = {
                "invoke": invoke,
                "type": nodedef.type,
                "node_id": node.id,
                "step": _step_of(ctx),
                "inputs": encode(dict(inputs)),
                "config": encode(config),
                "window": encode(ctx.window),
                "pure": nodedef.pure,
                "effects": sorted(nodedef.effects),
                "deadline_remaining_ms": _remaining_ms(ctx),
            }
        except CodecError as exc:
            message = f"'{node.id}': 입력을 워커로 보낼 수 없다: {exc}"
            raise EngineError("input_unsendable", message) from exc
        worker.set_busy(True)
        try:
            try:
                call = worker.request(params)
            except PeerLost:
                ctx.check_cancel()
                raise worker.died() from None
            except (TypeError, ValueError) as exc:
                raise EngineError(
                    "input_unsendable", f"'{node.id}': 입력을 워커로 보낼 수 없다: {exc}"
                ) from exc
            cancelled = self._serve(call, server, ctx)
        finally:
            worker.set_busy(False)
        return self._outcome(nodedef, call, server, ctx, config, cancelled)

    def _serve(self, call: Call, server: CtxServer, ctx: Context) -> Cancelled | None:
        """응답이 올 때까지 워커의 `ctx` 요청을 처리한다. 그 사이 취소·기한을 보면 워커 취소를
        시작하고(유예 타이머) 계속 기다린다 — 워커가 취소로 답하거나 유예 뒤 끝난다."""
        peer = self.worker.peer
        assert peer is not None
        call.add_done_callback(lambda _: peer.incoming.put(_WAKE))
        cancelled: Cancelled | None = None
        while not call.done():
            try:
                item = peer.incoming.get(timeout=_POLL_S)
            except queue.Empty:
                item = None
            if isinstance(item, Incoming) and item is not _WAKE:
                server.handle(peer, item)
            if cancelled is None and not call.done():
                try:
                    ctx.check_cancel()
                except Cancelled as exc:
                    cancelled = exc
                    self.worker.cancel()
        # 실행이 끝난 뒤 남은 ctx 요청(노드가 남긴 스레드 등)은 이 실행의 것이 아니다
        while True:
            try:
                item = peer.incoming.get_nowait()
            except queue.Empty:
                break
            if isinstance(item, Incoming) and item is not _WAKE:
                CtxServer.reject_stale(peer, item)
        return cancelled

    def _outcome(
        self,
        nodedef: NodeDef,
        call: Call,
        server: CtxServer,
        ctx: Context,
        config: Mapping[str, Any],
        cancelled: Cancelled | None,
    ) -> Result:
        try:
            reply = call.result()
        except PeerLost:
            if cancelled is not None:
                raise cancelled from None
            ctx.check_cancel()
            raise self.worker.died() from None
        except RpcError as exc:
            if cancelled is not None:
                raise cancelled from None
            if server.violations:
                raise server.violations[0] from None
            raise self._remote_error(exc, ctx, server) from None
        if server.violations:
            # 노드가 runner의 거부를 삼키고 정상으로 끝냈어도 error다
            raise server.violations[0]
        if server.stale is not None:
            # 노드가 재검증 실패를 삼키고 끝냈어도 그 입력은 하지 않았다 (처리되지 않은 fail)
            raise server.stale
        try:
            message = decode_message(reply.get("message"))
            if message is not None and not isinstance(message, str | SecretMessage):
                raise TypeError(f"message는 문자열·비밀값 메시지다: {type(message).__name__}")
            result = Result(reply["exit"], reply["kind"], decode(reply["outputs"]), message)
        except (KeyError, TypeError, CodecError) as exc:
            raise NodeContractError(f"{nodedef.type}: 워커 결과를 읽을 수 없다: {exc!r}") from exc
        if not isinstance(result.outputs, dict):
            raise NodeContractError(f"{nodedef.type}: 워커 결과의 outputs가 객체가 아니다")
        return check_remote_result(nodedef, result, config)

    def _remote_error(self, exc: RpcError, ctx: Context, server: CtxServer) -> BaseException:
        if exc.code == STALE_OBSERVATION:
            return server.stale or StaleObservation(exc.message)
        if exc.code == CANCELLED:
            ctx.check_cancel()  # runner 쪽 취소·기한이면 그 종류로 (DeadlineExceeded 포함)
            data = exc.data if isinstance(exc.data, dict) else {}
            if data.get("reason") == "deadline":  # pyright: ignore[reportUnknownMemberType]
                return DeadlineExceeded(exc.message)
            return Cancelled(exc.message)
        if exc.code == CONTEXT_VIOLATION:
            return ContextViolation(exc.message)
        if exc.code == NODE_CONTRACT:
            return NodeContractError(exc.message)
        if exc.code == NODE_ERROR:
            data = exc.data if isinstance(exc.data, dict) else {}
            trace = data.get("traceback")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if isinstance(trace, str) and trace:
                with contextlib.suppress(Exception):
                    ctx.log.error(trace)
            code = data.get("code")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if data.get("type") == "RunnerError" and code in server.engine_codes:  # pyright: ignore[reportUnknownMemberType]
                # 노드가 잡지 않은 runner 쪽 오류 (frame_expired 등): 그 코드 그대로
                message = data.get("message")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                return EngineError(str(code), str(message) if message else exc.message)  # pyright: ignore[reportUnknownArgumentType]
            return EngineError("node_error", exc.message)
        return EngineError("worker_protocol", f"워커가 알 수 없는 오류로 답했다: {exc}")


def _step_of(ctx: Context) -> str | None:
    step = getattr(ctx, "step", None)
    return step if isinstance(step, str) else None


def _remaining_ms(ctx: Context) -> int:
    remaining = getattr(ctx, "run_remaining_ms", None)
    return remaining if isinstance(remaining, int) else 2**31 - 1
