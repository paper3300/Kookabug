"""사람 전용 지식·정책 쓰기 (M8 계획 3.2·3.4·3.13, B4): 미지수 답, `kookabug.json` 블록.

daemon은 이 함수들을 사람 전용 메서드(`unknowns.answer`·`project.automation.set`·
`project.sources.set`, `ui_only` + `AGENT_DENIED`)에서만 부른다. Agent 연결의 경로는
`close_credentials`(UX14 — Agent가 테스트 계정을 직접 만들면 그 키의 계정 질문을 닫는다) 하나뿐이다.

- `answer_unknown`: 미지수 항목에 `answer{text, by: human, at}`·`state: answered`, rev+1(옛 rev는
  `history`). 지금 rev가 `base_rev`와 다르면 `revision_conflict`. 감사 이력에 남는다
- `set_config_block`: `kookabug.json`의 키 하나만 바꾼다(형식 검사, 지금 sha가 `base_sha256`와
  다르면 `revision_conflict`). 지식 잠금 + `filetx` 한 거래
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final, cast

from kookabug_core import filetx
from kookabug_core.canonical import canonical_dumps
from kookabug_core.knowledge import store
from kookabug_core.knowledge.formats import Actor, KnowledgeError, SecretCheck, now, shape_problem
from kookabug_core.knowledge.ops import log_into
from kookabug_core.workspace import WORKSPACE_FILE

__all__ = [
    "CONFIG_BLOCKS",
    "SETUP_BLOCKS",
    "SETUP_SETTINGS",
    "answer_unknown",
    "close_credentials",
    "set_config_block",
    "set_setup",
]

UNKNOWNS: Final = "knowledge/unknowns.json"
CONFIG_BLOCKS: Final = frozenset({"automation", "sources"})
"""`set_config_block`가 바꾸는 `kookabug.json` 키 (치트 블록은 `cheats.set_policy`)."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def answer_unknown(
    root: Path,
    unknown_id: str,
    base_rev: int,
    text: str,
    *,
    actor: Actor,
    check_secrets: SecretCheck,
    secret_exists: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """`secret_exists`는 credential 미지수(UX5)의 키가 등록됐는지 본다. credential 답은 사람이 준
    글을 쓰지 않고 키 이름만 담은 고정 글로 남긴다 (값이 지식에 남지 않게)."""
    if actor.is_agent:
        raise KnowledgeError("answer_reserved", "미지수 답은 사람만 단다")
    check_secrets([*actor.texts()])
    try:
        with filetx.locked(root):
            loaded = store.load(root, UNKNOWNS, "unknowns")
            doc = copy.deepcopy(loaded.doc)
            items = cast(list[dict[str, Any]], doc.get("unknowns") or [])
            pos = next((i for i, u in enumerate(items) if u.get("id") == unknown_id), None)
            if pos is None:
                raise KnowledgeError("unknown_id", "없는 미지수다", id=unknown_id)
            current = items[pos]
            if int(current["rev"]) != int(base_rev):
                raise KnowledgeError("revision_conflict", "미지수가 그사이 바뀌었다")
            if current.get("kind") == "credential":
                keys = [str(k) for k in current.get("secret_keys") or []]
                optional = {str(k) for k in current.get("optional_keys") or []}
                found = [k for k in keys if secret_exists is not None and secret_exists(k)]
                # 필수 키만 확인한다 (UX13 — 선택 키는 비워 두고 등록. 옛 질문은 전부 필수)
                missing = [k for k in keys if k not in optional and k not in found]
                if missing:
                    raise KnowledgeError(
                        "secret_missing", f"등록되지 않은 비밀값 키가 있다: {', '.join(missing)}"
                    )
                skipped = [k for k in keys if k not in found]
                text = f"테스트 계정을 비밀값으로 등록했다 (키: {', '.join(found)})"
                if skipped:
                    text += f" — 선택 키 {', '.join(skipped)}는 등록하지 않았다"
            check_secrets([("text", text)])
            entries = [_answer_item(doc, pos, text, "human")]
            _write_answers(root, doc, loaded.sha, entries, actor)
            return {"id": unknown_id, "rev": entries[0]["new_rev"]}
    except filetx.TxError as exc:
        raise KnowledgeError(exc.code, exc.message) from exc


def close_credentials(
    root: Path,
    created: list[str],
    *,
    actor: Actor,
    check_secrets: SecretCheck,
    secret_exists: Callable[[str], bool],
) -> list[str]:
    """Agent가 테스트 계정을 새로 만들었다 (UX14 B2): 만든 키(`created`)를 묻는 열린 credential
    미지수 중 필수 키가 모두 등록된 것을 답함으로 닫는다(`by: agent`, 키 이름만 담은 고정 글).
    사람만 답하는 규칙의 **유일한 예외**다 — credential 종류만, 값은 남기지 않는다. 닫은
    미지수 ID."""
    if not created:
        return []
    check_secrets([*actor.texts()])
    try:
        with filetx.locked(root):
            if not (root / UNKNOWNS).is_file():
                return []
            loaded = store.load(root, UNKNOWNS, "unknowns")
            doc = copy.deepcopy(loaded.doc)
            items = cast(list[dict[str, Any]], doc.get("unknowns") or [])
            entries: list[dict[str, Any]] = []
            for pos, item in enumerate(items):
                if item.get("kind") != "credential" or item.get("state") != "open":
                    continue
                keys = [str(k) for k in item.get("secret_keys") or []]
                if not set(keys) & set(created):
                    continue
                optional = {str(k) for k in item.get("optional_keys") or []}
                found = [k for k in keys if secret_exists(k)]
                if any(k not in optional and k not in found for k in keys):
                    continue  # 필수 키가 아직 없다 — 그대로 둔다
                text = f"Agent가 테스트 계정을 새로 만들었다 (키: {', '.join(found)})"
                check_secrets([("text", text)])
                entries.append(_answer_item(doc, pos, text, "agent"))
            if entries:
                _write_answers(root, doc, loaded.sha, entries, actor)
            return [str(e["id"]) for e in entries]
    except filetx.TxError as exc:
        raise KnowledgeError(exc.code, exc.message) from exc


def _answer_item(doc: dict[str, Any], pos: int, text: str, by: str) -> dict[str, Any]:
    """`doc`의 미지수 하나를 답함으로 (옛 rev는 history). 감사 이력 항목을 돌려준다."""
    items = cast(list[dict[str, Any]], doc["unknowns"])
    current = items[pos]
    doc.setdefault("history", []).append(copy.deepcopy(current))
    new = {
        **current,
        "rev": int(current["rev"]) + 1,
        "state": "answered",
        "answer": {"text": text, "by": by, "at": now()},
    }
    items[pos] = new
    return {
        "op": "unknown_answer",
        "file": UNKNOWNS,
        "id": current["id"],
        "base_rev": int(current["rev"]),
        "new_rev": new["rev"],
        "fields": ["answer", "state"],
        "result": "applied",
    }


def _write_answers(
    root: Path, doc: dict[str, Any], sha: str | None, entries: list[dict[str, Any]], actor: Actor
) -> None:
    doc["revision"] = int(doc.get("revision", 0)) + 1
    problem = shape_problem(doc, "unknowns")
    if problem is not None:
        raise KnowledgeError("format", f"미지수 형식이 틀렸다 ({problem})")
    tx = filetx.Tx(root)
    tx.write(UNKNOWNS, store.encode(doc), expect_sha=sha)
    log_into(root, tx, entries, actor)
    tx.commit()


def set_config_block(root: Path, key: str, value: Any, *, base_sha256: str) -> str:
    """`kookabug.json`의 `key` 블록만 바꾼다. 새 sha."""
    if key not in CONFIG_BLOCKS:
        raise KnowledgeError("format", f"바꿀 수 없는 설정 블록이다: {key}")
    return _write_config(root, {key: value}, {}, base_sha256=base_sha256)


SETUP_BLOCKS: Final = frozenset({"record", "retention"})
SETUP_SETTINGS: Final = frozenset({"game.title", "game.client_size"})


def set_setup(
    root: Path,
    blocks: dict[str, Any],
    settings: dict[str, Any],
    *,
    base_sha256: str,
) -> str:
    """마법사 2·8단계(M8 B7): `record`·`retention` 블록과 팀 게임 설정 키를 한 거래로. 새 sha."""
    if set(blocks) - SETUP_BLOCKS or set(settings) - SETUP_SETTINGS:
        raise KnowledgeError("format", "마법사가 바꿀 수 없는 설정이다")
    return _write_config(root, blocks, settings, base_sha256=base_sha256)


def _write_config(
    root: Path, blocks: dict[str, Any], settings: dict[str, Any], *, base_sha256: str
) -> str:
    try:
        with filetx.locked(root):
            data = (root / WORKSPACE_FILE).read_bytes()
            if _sha(data) != base_sha256:
                raise KnowledgeError("revision_conflict", "kookabug.json이 그사이 바뀌었다")
            config = json.loads(data.decode("utf-8-sig"))
            config.update(blocks)
            if settings:
                config["settings"] = {**dict(config.get("settings") or {}), **settings}
            problem = shape_problem(config, "workspace")
            if problem is not None:
                names = ", ".join(sorted([*blocks, *settings]))
                raise KnowledgeError("format", f"{names} 형식이 틀렸다 ({problem})")
            body = canonical_dumps(config).encode("utf-8")
            tx = filetx.Tx(root)
            tx.write(WORKSPACE_FILE, body, expect_sha=base_sha256)
            tx.commit()
            return _sha(body)
    except filetx.TxError as exc:
        raise KnowledgeError(exc.code, exc.message) from exc
