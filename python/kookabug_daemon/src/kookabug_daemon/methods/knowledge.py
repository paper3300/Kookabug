"""지식 메서드 (M8 계획 3.3·3.4·3.13, B4) — 엄격: 지식 쓰기 경계·비밀값.

Agent 도구 (툴셋 `knowledge`): `knowledge.search`·`knowledge.get`(조회), `knowledge.apply`·
`wiki.write`(변경). 쓰기는 코어 `knowledge.ops` 한 경로뿐이고, 주체는 연결의 실제 주체
(`actor_of` — 작업 토큰이면 작업 ID까지)·글자 검사는 보호 기록의 비밀값 키(`checker_of`)다. 그래서
B1의 경계(정책 경로 차단·`human` 근거·치트 채택·`expected` 주장 작업 기준 덧씌움 R4)가 실제 연결에
그대로 걸린다.

사람 전용 (`ui_only` + `AGENT_DENIED`): `unknowns.answer`·`project.automation.set`·
`project.sources.set`·`sources.check`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final, cast

from kookabug_core import filetx, playbooks
from kookabug_core.knowledge import human, ops, sources, store, wiki_index
from kookabug_core.knowledge.formats import KnowledgeError, file_kind, file_rel
from kookabug_core.workspace import Workspace, WorkspaceError
from kookabug_daemon.methods import Call, MethodSpec
from kookabug_daemon.methods.accounts import secret_exists
from kookabug_daemon.methods.adopt import actor_of, checker_of
from kookabug_daemon.protocol import RequestFailed, request_failed_codes

__all__ = ["METHODS", "knowledge_failed", "run_guarded"]

_MAP: Final[Mapping[str, str]] = {
    "unknown_id": "not_found",
    "path_outside_workspace": "policy_path",
    "category_unknown": "not_found",
    "tx_invalid": "io_error",
}
SEARCH_LIMIT: Final = 50
WAITING: Final = "waiting"
"""활동 기록 결과: 사람 답을 기다리기 시작함 (UX13 A4 — `kb_question_wait`)."""


def knowledge_failed(exc: KnowledgeError | filetx.TxError) -> RequestFailed:
    """코어 거부 → daemon 오류. 메시지·필드에 요청 글자 값을 넣지 않는다(코어가 이미 고정 글자)."""
    code = _MAP.get(exc.code, exc.code)
    fields = dict(getattr(exc, "fields", {}) or {})
    if code == "format":
        return RequestFailed("validation_failed", exc.message, diagnostics=[])
    if code == "not_found":
        return RequestFailed("not_found", exc.message, path=str(fields.get("id", "")))
    if code == "revision_conflict":
        # 위키는 지금 sha256을 준다 (UX7 F — 다시 읽지 않고도 base_sha256으로 다시 쓸 수 있게)
        current = fields.get("sha256")
        return RequestFailed(
            "revision_conflict",
            exc.message,
            revision=current if isinstance(current, str) else None,
        )
    if code in request_failed_codes():
        # 오류 data 계약(`RequestFailedData`)에 있는 필드만 — 없는 필드(예: R5 `hash`)를 실으면
        # 응답 검사가 internal_error로 바꾼다
        safe = {k: v for k, v in fields.items() if k in ("field", "reason")}
        return RequestFailed(code, exc.message, **safe)
    return RequestFailed("io_error", exc.message, message=exc.message)


def run_guarded(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except (KnowledgeError, filetx.TxError) as exc:
        raise knowledge_failed(exc) from exc
    except WorkspaceError as exc:
        raise RequestFailed("io_error", str(exc), message=str(exc)) from exc


def _changed(call: Call, files: Iterable[str]) -> None:
    notify = getattr(call.daemon, "knowledge_changed", None)
    if notify is not None:
        notify(sorted(set(files)))


# ---------------------------------------------------------------- 조회


_fold = wiki_index.fold
"""맞추기 규칙 (NFKC·공백 제거·대소문자 무시) — 위키 본문 찾기(UX16 C1)와 같은 함수."""


_TEXT_KEYS: Final = (
    "statement", "subject", "property", "title", "advice", "question", "effect", "note", "value",
    "how",
)  # fmt: skip


def _texts(item: Mapping[str, Any]) -> str:
    parts = [str(item.get("id", ""))]
    for key in _TEXT_KEYS:
        value = item.get(key)
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            parts.append(str(value))
    return " · ".join(p for p in parts if p)


def _files(root: Any) -> list[str]:
    return [*(f"features/{f}" for f in store.feature_files(root)), "lessons", "cheats", "unknowns"]


def _load(root: Any, file: str) -> store.Loaded:
    found = file_kind(file)
    if found is None:
        raise KnowledgeError("policy_path", "지식 파일은 features/<기능>·lessons·cheats·unknowns다")
    kind, feature = found
    return store.load(root, file_rel(file), kind, feature)


def _items(file: str, doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    kind = file_kind(file)
    key = {"claims": "claims", "lessons": "lessons", "cheats": "cheats", "unknowns": "unknowns"}[
        kind[0] if kind else "claims"
    ]
    return [cast(dict[str, Any], i) for i in cast(list[Any], doc.get(key) or [])]


def _search_sync(call: Call) -> dict[str, Any]:
    p = call.params
    root = call.daemon.root
    needle = _fold(str(p["query"]))
    wanted = [str(f) for f in p.get("files") or _files(root)]
    limit = int(p.get("limit", SEARCH_LIMIT))
    matches: list[dict[str, Any]] = []
    truncated = False
    for file in wanted:
        doc = _load(root, file).doc
        for item in _items(file, doc):
            text = _texts(item)
            if needle not in _fold(text):
                continue
            if len(matches) >= limit:
                truncated = True
                break
            matches.append(
                {
                    "file": file,
                    "id": str(item.get("id", "")),
                    "rev": item.get("rev") if isinstance(item.get("rev"), int) else None,
                    "kind": item.get("kind") if isinstance(item.get("kind"), str) else None,
                    "status": next(
                        (item[k] for k in ("status", "state") if isinstance(item.get(k), str)),
                        None,
                    ),
                    "text": text[:400],
                }
            )
    out: dict[str, Any] = {"matches": matches, "truncated": truncated}
    if not p.get("files"):
        # UX16 C1: 위키 본문도 (지식 파일을 골라 찾을 때는 그 파일만)
        hits, more = wiki_index.search(root, str(p["query"]), safe=_safe_text(call))
        out["wiki"] = [h.to_dict() for h in hits]
        out["wiki_truncated"] = more
    return out


def _safe_text(call: Call) -> Callable[[str], bool]:
    """위키 줄을 돌려줘도 되는가 — `wiki.read`와 같은 글자 검사(Kookabug 자체 자격 증명)."""
    check = checker_of(call)

    def safe(text: str) -> bool:
        try:
            check([("text", text)])
        except KnowledgeError:
            return False
        return True

    return safe


async def _search(call: Call) -> dict[str, Any]:
    return await asyncio.to_thread(run_guarded, _search_sync, call)


def _get_sync(call: Call) -> dict[str, Any]:
    root = call.daemon.root
    file = str(call.params["file"])
    loaded = _load(root, file)
    out: dict[str, Any] = {
        "file": file,
        "revision": int(loaded.doc.get("revision", 0)),
        "sha256": loaded.sha,
        "working": [],
    }
    found = file_kind(file)
    if found is not None and found[0] == "claims" and found[1] is not None:
        # 작업 기준 주장 덧씌움 (R4): 팀 파일에 아직 반영되지 않은 Agent 변경
        out["working"] = list(store.load_working_claims(root, found[1]).doc.get("claims") or [])
    item_id = call.params.get("id")
    if item_id is None:
        out["doc"] = loaded.doc
        return out
    item = next((i for i in _items(file, loaded.doc) if i.get("id") == item_id), None)
    if item is None:
        raise KnowledgeError("unknown_id", "없는 항목이다", id=str(item_id))
    out["item"] = item
    return out


async def _get(call: Call) -> dict[str, Any]:
    return await asyncio.to_thread(run_guarded, _get_sync, call)


# ---------------------------------------------------------------- 변경 (Agent 도구)


def _question_rule(call: Call) -> playbooks.QuestionRule | None:
    """작업 연결이면 그 작업 플레이북의 사람 질문 규칙 (UX5). 작업 밖 연결은 제한 없음."""
    job_id = call.principal.job
    if job_id is None:
        return None
    job = call.daemon.jobs.get(job_id)
    return None if job is None else playbooks.question_rule(job.playbook)


def _apply_sync(call: Call) -> dict[str, Any]:
    result = ops.apply(
        call.daemon.root,
        {"request_id": call.params["request_id"], "ops": call.params["ops"]},
        actor=actor_of(call),
        check_secrets=checker_of(call),
        questions=_question_rule(call),
    )
    _changed(call, ["knowledge"])
    return result


async def _apply(call: Call) -> dict[str, Any]:
    return await asyncio.to_thread(run_guarded, _apply_sync, call)


def _wiki_sync(call: Call) -> dict[str, Any]:
    p = call.params
    base = p.get("base_sha256")
    result = ops.wiki_write(
        call.daemon.root,
        str(p["path"]),
        str(p["text"]),
        None if base is None else str(base),
        actor=actor_of(call),
        check_secrets=checker_of(call),
    )
    _changed(call, [str(result["path"])])
    return result


async def _wiki(call: Call) -> dict[str, Any]:
    return await asyncio.to_thread(run_guarded, _wiki_sync, call)


def _wiki_read_sync(call: Call) -> dict[str, Any]:
    got = run_guarded(ops.wiki_read, call.daemon.root, str(call.params["path"]))
    # 읽은 글도 쓰기와 같은 글자 검사를 지난다 (UX7 검수 1 High 2). 비밀값이 있거나 검사할 수 없으면
    # 원문을 주지 않는다 — 가린 본문도 주지 않는다(그 글로 다시 써서 원문을 덮는 사고를 막는다).
    # sha256은 파일 바이트의 해시라 값이 새지 않아 준다
    try:
        checker_of(call)([("text", str(got["text"]))])
    except KnowledgeError as exc:
        why = "비밀값이 들어 있어" if exc.code == "secret_in_text" else "비밀값을 확인할 수 없어"
        raise RequestFailed(
            exc.code if exc.code in ("secret_in_text", "secret_unchecked") else "secret_unchecked",
            f"위키 페이지 {got['path']}에 {why} 원문을 돌려주지 않는다 — 사람이 그 페이지를 고쳐야 "
            "한다 (이 페이지는 Agent가 다시 쓰지 않는다)",
            field="text",
            revision=str(got["sha256"]),
        ) from exc
    return got


async def _wiki_read(call: Call) -> dict[str, Any]:
    """`wiki.read` (`kb_wiki_read`, UX7 F): 글과 sha256 (`kb_wiki_write`의 base_sha256)."""
    return await asyncio.to_thread(_wiki_read_sync, call)


QUESTION_WAIT_MAX_MS: Final = 600_000
QUESTION_POLL_S: Final = 1.0


def _unknown_item(root: Any, unknown_id: str) -> dict[str, Any]:
    doc = _load(root, "unknowns").doc
    item = next((u for u in _items("unknowns", doc) if u.get("id") == unknown_id), None)
    if item is None:
        raise KnowledgeError("unknown_id", "없는 미지수다", id=unknown_id)
    return item


async def _question_wait(call: Call) -> dict[str, Any]:
    """`question.wait` (`kb_question_wait`, UX7 B): 미지수가 답함(`answered`)이 되거나 기한까지
    기다린다. 작업이 살아 있는 채로 — 작업 연결이면 기다리는 동안 작업 상태에 "계정 등록 대기"를
    둔다. 답 글·비밀값 원문은 주지 않는다(키 이름만)."""
    root = call.daemon.root
    unknown_id = str(call.params["id"])
    wait_ms = min(int(call.params.get("wait_ms") or 0), QUESTION_WAIT_MAX_MS)
    item = await asyncio.to_thread(run_guarded, _unknown_item, root, unknown_id)
    kind = "credential" if item.get("kind") == "credential" else "question"
    loop = asyncio.get_running_loop()
    start = loop.time()
    job = call.principal.job
    if job is not None and item.get("state") == "open" and wait_ms > 0:
        call.daemon.jobs.set_waiting(job, kind)
        # 대기 시작을 활동 기록에 (UX13 A4 — 답이 올 때까지 이 호출의 줄이 안 생겨 바깥에서 "사람
        # 답 대기 중"을 볼 수 없었다). 작업 패널의 대기 표시와 같은 근거다
        await asyncio.to_thread(
            call.daemon.jobs.record_activity,
            job,
            "kb_question_wait",
            WAITING,
            f"{unknown_id} ({kind})",
        )
    try:
        while item.get("state") == "open" and loop.time() - start < wait_ms / 1000:
            await asyncio.sleep(min(QUESTION_POLL_S, max(0.05, wait_ms / 1000)))
            if job is not None:
                call.daemon.jobs.require_alive(call.principal)  # 작업이 끝났으면 그만 기다린다
            item = await asyncio.to_thread(run_guarded, _unknown_item, root, unknown_id)
    finally:
        if job is not None:
            call.daemon.jobs.set_waiting(job, None)
    keys = [str(k) for k in item.get("secret_keys") or [] if isinstance(k, str)]
    optional = [k for k in keys if k in (item.get("optional_keys") or [])]
    state = str(item.get("state", "open"))
    out: dict[str, Any] = {
        "id": unknown_id,
        "state": state if state in ("open", "answered", "dropped") else "open",
        "kind": kind,
        "secret_keys": keys,
        "answered": state == "answered",
        "waited_ms": int((loop.time() - start) * 1000),
    }
    if optional:
        out["optional_keys"] = optional
        if state == "answered":
            # 사람이 비워 두고 등록한 선택 키 — Agent는 그 키를 쓰지 않는다 (UX13 A2)
            exists = secret_exists(call.daemon)
            out["missing_keys"] = [k for k in optional if not await asyncio.to_thread(exists, k)]
    return out


# ---------------------------------------------------------------- 사람 전용


def _answer_sync(call: Call) -> dict[str, Any]:
    p = call.params
    result = human.answer_unknown(
        call.daemon.root,
        str(p["id"]),
        int(p["base_rev"]),
        str(p["text"]),
        actor=actor_of(call),
        check_secrets=checker_of(call),
        secret_exists=secret_exists(call.daemon),
    )
    _changed(call, [human.UNKNOWNS])
    return result


async def _answer(call: Call) -> dict[str, Any]:
    return await asyncio.to_thread(run_guarded, _answer_sync, call)


def _block(key: str) -> Callable[[Call], Any]:
    async def handler(call: Call) -> dict[str, Any]:
        sha = await asyncio.to_thread(
            run_guarded,
            human.set_config_block,
            call.daemon.root,
            key,
            call.params["value"],
            base_sha256=str(call.params["base_sha256"]),
        )
        return {"sha256": sha}

    return handler


def _check_sync(call: Call) -> dict[str, Any]:
    return {"sources": sources.check_sources(Workspace.open(call.daemon.root))}


async def _check(call: Call) -> dict[str, Any]:
    return await asyncio.to_thread(run_guarded, _check_sync, call)


METHODS: Final[dict[str, MethodSpec]] = {
    "knowledge.search": MethodSpec(_search),
    "knowledge.get": MethodSpec(_get),
    "knowledge.apply": MethodSpec(_apply),
    "wiki.write": MethodSpec(_wiki),
    "wiki.read": MethodSpec(_wiki_read),
    "question.wait": MethodSpec(_question_wait),
    "unknowns.answer": MethodSpec(_answer),
    "project.automation.set": MethodSpec(_block("automation")),
    "project.sources.set": MethodSpec(_block("sources")),
    "sources.check": MethodSpec(_check),
}
