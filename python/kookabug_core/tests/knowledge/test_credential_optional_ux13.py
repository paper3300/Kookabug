"""UX13 A1·A2 (코어): 계정 질문의 선택 키 (`optional_keys`).

- 선택 키는 비워 두고 등록해도 질문이 답함이 된다(필수 키만 확인). 필수 키가 비면 `secret_missing`
- 옛 질문(선택 키 없음)은 지금처럼 전부 필수
- 형식: 선택 키는 `secret_keys` 안, 필수 키가 하나는 있어야, credential에만
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from knowledge.test_questions_ux5 import add, no_secret, question, unknowns

from kb_testing.sample_game import copy_example_workspace
from kookabug_core.knowledge import human
from kookabug_core.knowledge.formats import Actor, KnowledgeError

KEYS = ["login.id", "login.password"]


def _answer(root: Path, item: dict[str, Any], registered: set[str]) -> dict[str, Any]:
    return human.answer_unknown(
        root,
        item["id"],
        item["rev"],
        "테스트 계정 등록",
        actor=Actor("human", "ui:1"),
        check_secrets=no_secret,
        secret_exists=lambda key: key in registered,
    )


def test_optional_key_left_empty_answers(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    login = {**question("로그인 화면", kind="credential", keys=KEYS)}
    login["optional_keys"] = ["login.password"]
    add(root, "o1", [login], "entry")
    item = unknowns(root)[0]
    assert item["optional_keys"] == ["login.password"]
    registered: set[str] = set()
    # 필수 키가 비면 등록 안 됨
    with pytest.raises(KnowledgeError) as caught:
        _answer(root, item, registered)
    assert caught.value.code == "secret_missing" and "login.id" in caught.value.message
    assert "login.password" not in caught.value.message
    # 필수 키만 등록 → 답함 (선택 키는 등록 안 한 것으로 남긴다)
    registered.add("login.id")
    _answer(root, item, registered)
    after = unknowns(root)[0]
    assert after["state"] == "answered"
    text = after["answer"]["text"]
    assert "키: login.id)" in text and "선택 키 login.password는 등록하지 않았다" in text


def test_optional_key_filled_is_listed(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    login = {**question("로그인 화면", kind="credential", keys=KEYS), "optional_keys": [KEYS[1]]}
    add(root, "o2", [login], "entry")
    item = unknowns(root)[0]
    _answer(root, item, set(KEYS))
    text = unknowns(root)[0]["answer"]["text"]
    assert "키: login.id, login.password)" in text and "선택 키" not in text


def test_old_question_needs_every_key(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    add(root, "o3", [question("로그인 화면", kind="credential", keys=KEYS)], "entry")
    item = unknowns(root)[0]
    assert "optional_keys" not in item
    with pytest.raises(KnowledgeError) as caught:
        _answer(root, item, {"login.id"})
    assert caught.value.code == "secret_missing" and "login.password" in caught.value.message


@pytest.mark.parametrize(
    ("kind", "keys", "optional", "word"),
    [
        ("credential", KEYS, ["login.pin"], "secret_keys 안의 키"),
        ("credential", KEYS, KEYS, "필수 키가 하나는"),
        (None, None, ["login.id"], "credential 미지수에만"),
    ],
)
def test_optional_keys_format(
    tmp_path: Path, kind: str | None, keys: list[str] | None, optional: list[str], word: str
) -> None:
    root = copy_example_workspace(tmp_path)
    item = {**question("질문", kind=kind, keys=keys), "optional_keys": optional}
    with pytest.raises(KnowledgeError) as caught:
        add(root, "bad", [item], "entry" if kind else "triage")
    assert word in caught.value.message
