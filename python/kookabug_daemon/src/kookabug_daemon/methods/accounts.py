"""`test_account.create` (`kb_test_account_create`, UX14 B): Agent가 테스트 계정 값을 직접 만든다.

개발 서버처럼 새 계정을 바로 만들 수 있는 게임이면 사람에게 묻지 않고 Agent가 키마다 새 값을 만들어
이 워크스페이스 비밀값(자격 증명 관리자 `kookabug:<ID>:<키>` — 실행의 `$secret`이 읽는 같은 곳)에
저장한다. 팀 정책 `automation.test_accounts.self_create`(기본 켬)가 꺼져 있으면 `policy_denied`.

- 값: 접두어(기본 `kb`) + 날짜(MMDD, 숫자를 쓰는 글자 종류만) + 무작위 — 키별 최대 길이·글자 종류
- 이미 있는 키는 `exists` (하나라도 있으면 아무것도 쓰지 않는다). `replace`면 새 값으로 바꾼다.
  환경 변수(`KOOKABUG_SECRET_<키>`)로 준 키는 실행에서 환경 변수가 먼저라 바꾸지 않는다(`exists`)
- 만든 키를 묻는 열린 계정 질문(credential 미지수)은 필수 키가 다 있으면 Agent 답으로 닫는다
  (`human.close_credentials`, `by: agent`)
- 결과에 만든 값을 준다(버리는 테스트 계정 — 게임 비밀값 가림은 UX11 B부터 하지 않음). 활동 기록
  대상은 키 이름만(`activity.short_target`)
"""

from __future__ import annotations

import asyncio
import os
import secrets
import string
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Final

from kookabug_core.knowledge import human
from kookabug_core.win.credentials import CredentialError
from kookabug_core.workspace import (
    Workspace,
    WorkspaceError,
    secret_env_name,
    workspace_id,
)
from kookabug_daemon.methods import Call, MethodSpec
from kookabug_daemon.methods.adopt import actor_of, checker_of, guarded
from kookabug_daemon.protocol import RequestFailed

__all__ = ["CHARSETS", "METHODS", "credential_store", "make_value", "secret_exists"]

CHARSETS: Final[Mapping[str, str]] = {
    "lower_digits": string.ascii_lowercase + string.digits,
    "alnum": string.ascii_letters + string.digits,
    "lower": string.ascii_lowercase,
    "digits": string.digits,
}
DEFAULT_CHARSET: Final = "lower_digits"
DEFAULT_PREFIX: Final = "kb"
DEFAULT_MAX_LENGTH: Final = 16
MIN_RANDOM: Final = 4
MAX_RANDOM: Final = 8
POLICY_TEXT: Final = (
    "이 워크스페이스는 Agent가 테스트 계정을 만들지 않는다(automation.test_accounts.self_create "
    "꺼짐) — 사람에게 계정 질문을 남긴다(kb_knowledge_apply, kind credential)"
)


NO_ID_TEXT: Final = (
    "이 워크스페이스에는 아직 ID(kookabug.json id)가 없어 비밀값을 둘 곳이 없다 — Agent는 정책 "
    "파일을 바꾸지 않는다. 사람에게 계정 질문을 남긴다(사람이 등록하면 ID가 생긴다)"
)


def credential_store(daemon: Any) -> Any:
    """비밀값 저장소: 검사가 바꿔 끼운 `daemon.credential_store`, 없으면 자격 증명 관리자."""
    store = getattr(daemon, "credential_store", None)
    if store is not None:
        return store
    if sys.platform != "win32":
        text = "자격 증명 관리자는 Windows에서만 쓸 수 있다"
        raise RequestFailed("platform_unavailable", text, message=text)
    from kookabug_core.win.credentials import CredentialStore

    return CredentialStore()


def secret_exists(daemon: Any) -> Callable[[str], bool]:
    """키가 이 워크스페이스 비밀값으로 있나 (환경 변수 → 자격 증명 관리자, UX5). 값은 보지
    않는다."""

    def exists(key: str) -> bool:
        if os.environ.get(secret_env_name(key)):
            return True
        try:
            store = credential_store(daemon)
            wid = workspace_id(Workspace.open(daemon.root))
            return wid is not None and key in store.keys(wid)
        except RequestFailed, WorkspaceError, CredentialError:
            return False

    return exists


def make_value(spec: Mapping[str, Any], today: datetime | None = None) -> str:
    """키 하나의 새 값: 접두어 + 날짜(MMDD) + 무작위. 최대 길이 안에서 무작위가 4자 이상 되게
    접두어·날짜를 줄인다. 접두어는 그 글자 종류에 없는 글자를 뺀다."""
    alphabet = CHARSETS[str(spec.get("charset") or DEFAULT_CHARSET)]
    max_length = int(spec.get("max_length") or DEFAULT_MAX_LENGTH)
    default_prefix = "" if alphabet == string.digits else DEFAULT_PREFIX
    prefix = "".join(c for c in str(spec.get("prefix", default_prefix)) if c in alphabet)[:16]
    date = (today or datetime.now()).strftime("%m%d") if "0" in alphabet else ""
    head = (prefix + date)[: max(0, max_length - MIN_RANDOM)]
    size = min(MAX_RANDOM, max_length - len(head))
    return head + "".join(secrets.choice(alphabet) for _ in range(size))


def _create_sync(call: Call) -> dict[str, Any]:
    daemon = call.daemon
    workspace = Workspace.open(daemon.root)
    if not workspace.automation()["test_accounts"]["self_create"]:
        raise RequestFailed("policy_denied", POLICY_TEXT, message=POLICY_TEXT)
    specs = [dict(s) for s in call.params["keys"]]
    names = [str(s["key"]) for s in specs]
    if len(set(names)) != len(names):
        raise RequestFailed("validation_failed", "같은 키를 두 번 줬다", diagnostics=[])
    replace = bool(call.params.get("replace", False))
    try:
        return _create_keys(call, specs, names, replace)
    except CredentialError as exc:
        raise RequestFailed("io_error", str(exc), message=str(exc)) from exc


def _create_keys(
    call: Call, specs: list[dict[str, Any]], names: list[str], replace: bool
) -> dict[str, Any]:
    daemon = call.daemon
    store = credential_store(daemon)
    # Agent 도구는 정책 파일(`kookabug.json`)에 워크스페이스 ID를 쓰지 않는다 (UX13·14 검수 1 Low)
    wid = workspace_id(Workspace.open(daemon.root))
    if wid is None:
        raise RequestFailed("policy_denied", NO_ID_TEXT, message=NO_ID_TEXT)
    existing = set(store.keys(wid))
    # 하나라도 막히면 아무것도 쓰지 않는다
    for key in names:
        if os.environ.get(secret_env_name(key)):
            raise RequestFailed(
                "exists",
                f"비밀값 '{key}'은(는) 환경 변수로 주어져 있다 — 실행에서 그 값이 먼저라 "
                "바꾸지 않는다",
                revision=None,
            )
        if key in existing and not replace:
            raise RequestFailed(
                "exists",
                f"비밀값 '{key}'이(가) 이미 있다 — 그 계정을 쓴다(막혔으면 replace: true로 새로)",
                revision=None,
            )
    accounts: list[dict[str, Any]] = []
    for spec, key in zip(specs, names, strict=True):
        value = make_value(spec)
        store.write(wid, key, value)
        accounts.append({"key": key, "value": value, "replaced": key in existing})
    answered = human.close_credentials(
        daemon.root,
        names,
        actor=actor_of(call),
        check_secrets=checker_of(call),
        secret_exists=secret_exists(daemon),
    )
    if answered:
        notify = getattr(daemon, "knowledge_changed", None)
        if notify is not None:
            notify([human.UNKNOWNS])
    return {"accounts": accounts, "answered": answered}


async def _create(call: Call) -> dict[str, Any]:
    return await asyncio.to_thread(guarded, _create_sync, call)


METHODS: Final[dict[str, MethodSpec]] = {
    "test_account.create": MethodSpec(_create),
}
