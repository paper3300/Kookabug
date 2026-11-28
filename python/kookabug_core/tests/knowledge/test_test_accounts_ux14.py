"""UX14 (코어): 테스트 계정 정책 기본값과 Agent 답으로 계정 질문 닫기.

- `automation.test_accounts.self_create`는 기본 켬, 끄면 꺼짐
- `close_credentials`: 만든 키를 묻는 열린 credential 질문만 `by: agent`로 닫는다(필수 키가 다
  있을 때). 다른 종류 질문은 닫지 않고, Agent의 일반 답(`answer_unknown`)은 여전히 거부
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from knowledge.test_questions_ux5 import add, agent, no_secret, question, unknowns

from kb_testing.sample_game import copy_example_workspace
from kookabug_core.knowledge import human
from kookabug_core.knowledge.formats import KnowledgeError
from kookabug_core.workspace import Workspace

KEYS = ["login.id", "login.password"]


def test_policy_default_on_and_off(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    assert Workspace.open(root).automation()["test_accounts"] == {"self_create": True}
    config = json.loads((root / "kookabug.json").read_text("utf-8"))
    config["automation"] = {
        "format": "kookabug.automation/0",
        "test_accounts": {"self_create": False},
    }
    (root / "kookabug.json").write_text(json.dumps(config), encoding="utf-8")
    automation = Workspace.open(root).automation()
    assert automation["test_accounts"] == {"self_create": False}
    assert automation["budget"]["runs"] == 30  # 나머지는 기본값 그대로


def test_agent_closes_only_matching_credential(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    id_only = {**question("로그인 팝업", kind="credential", keys=KEYS)}
    id_only["optional_keys"] = ["login.password"]
    other = question("다른 서버 계정", kind="credential", keys=["admin.id"])
    add(root, "a1", [id_only, other], "entry")
    add(root, "a2", [question("일반 질문")], "triage")
    by_question = {u["question"]: u for u in unknowns(root)}
    registered = {"login.id"}

    closed = human.close_credentials(
        root,
        ["login.id"],
        actor=agent(),
        check_secrets=no_secret,
        secret_exists=lambda key: key in registered,
    )
    assert closed == [by_question["로그인 팝업"]["id"]]
    after = {u["question"]: u for u in unknowns(root)}
    login = after["로그인 팝업"]
    assert login["state"] == "answered" and login["answer"]["by"] == "agent"
    assert login["answer"]["text"] == "Agent가 테스트 계정을 새로 만들었다 (키: login.id)"
    # 만든 키를 묻지 않는 질문·일반 질문은 그대로
    assert after["다른 서버 계정"]["state"] == "open"
    assert after["일반 질문"]["state"] == "open"
    # 다시 불러도 닫을 것이 없다
    assert (
        human.close_credentials(
            root, ["login.id"], actor=agent(), check_secrets=no_secret, secret_exists=lambda _: True
        )
        == []
    )


def test_required_key_missing_keeps_question_open(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    add(root, "b1", [question("로그인", kind="credential", keys=KEYS)], "entry")
    closed = human.close_credentials(
        root,
        ["login.id"],
        actor=agent(),
        check_secrets=no_secret,
        secret_exists=lambda key: key == "login.id",  # 비밀번호(필수)가 없다
    )
    assert closed == [] and unknowns(root)[0]["state"] == "open"


def test_agent_plain_answer_still_reserved(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    add(root, "c1", [question("로그인", kind="credential", keys=["login.id"])], "entry")
    item = unknowns(root)[0]
    with pytest.raises(KnowledgeError) as caught:
        human.answer_unknown(
            root,
            item["id"],
            item["rev"],
            "답",
            actor=agent(),
            check_secrets=no_secret,
            secret_exists=lambda _: True,
        )
    assert caught.value.code == "answer_reserved"
