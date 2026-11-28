"""UX13·14 검수 1 수정 (코어).

- Mid: revise로 계정 질문 형식(`optional_keys`·`renew_keys`)을 우회하지 못한다. 질문 규칙이 있는
  작업은 그 칸을 바꾸지 못한다(`question_limit`)
- Mid: 정책 digest(`policy_sha`)는 자동 채택 판정 키만 — 테스트 계정 정책이 늘거나 바뀌어도 그대로
  (UX14 전 digest와 같음), 자동 채택 수(조건 7)도 그대로
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from knowledge.test_questions_ux5 import add, agent, no_secret, question, unknowns

from kb_testing.sample_game import copy_example_workspace
from kookabug_core import adopt as rules
from kookabug_core import playbooks
from kookabug_core.canonical import canonical_dumps
from kookabug_core.knowledge import human, ops
from kookabug_core.knowledge.formats import KnowledgeError
from kookabug_core.workspace import Workspace

KEYS = ["login.id", "login.password"]
BEFORE_UX14 = "f2d10d525f21e35fbe2178e43b12fb211a039cf4d4dfda7ccaae9dc0ffca3ae0"
"""기본 워크스페이스의 UX14 전 정책 digest (그때 `automation()`은 format·auto_repair·forbidden·
budget만 줬다)."""


def _revise(
    root: Path, item: dict[str, Any], changes: dict[str, Any], playbook: str | None
) -> None:
    ops.apply(
        root,
        {
            "request_id": f"r-{len(json.dumps(changes))}-{playbook}",
            "ops": [
                {
                    "op": "revise",
                    "file": "unknowns",
                    "id": item["id"],
                    "base_rev": item["rev"],
                    "changes": changes,
                }
            ],
        },
        actor=agent(),
        check_secrets=no_secret,
        questions=playbooks.question_rule(playbook),
    )


@pytest.mark.parametrize("field", ["optional_keys", "renew_keys"])
def test_entry_job_cannot_revise_question_keys(tmp_path: Path, field: str) -> None:
    """검수 probe P1: entry 작업이 revise로 필수 키를 전부 선택으로 바꾸면 Agent 답으로 닫혔다."""
    root = copy_example_workspace(tmp_path)
    add(root, "q1", [question("로그인", kind="credential", keys=KEYS)], "entry")
    item = unknowns(root)[0]
    with pytest.raises(KnowledgeError) as caught:
        _revise(root, item, {field: list(KEYS)}, "entry")
    assert caught.value.code == "question_limit"
    assert field not in unknowns(root)[0]
    # 그래서 아이디만 만들어도 질문은 닫히지 않는다 (비밀번호는 필수 그대로)
    closed = human.close_credentials(
        root,
        ["login.id"],
        actor=agent(),
        check_secrets=no_secret,
        secret_exists=lambda key: key == "login.id",
    )
    assert closed == []


@pytest.mark.parametrize(
    ("changes", "word"),
    [
        ({"optional_keys": list(KEYS)}, "필수 키가 하나는"),
        ({"optional_keys": ["nope.key"]}, "secret_keys 안의 키"),  # 검수 probe P1b
        ({"renew_keys": ["nope.key"]}, "secret_keys 안의 키"),
        ({"kind": "question"}, "credential 미지수에만"),
        ({"secret_keys": ["login.id"]}, "secret_keys 안의 키"),  # 남은 선택 키가 밖으로
    ],
)
def test_revise_rechecks_credential_shape(
    tmp_path: Path, changes: dict[str, Any], word: str
) -> None:
    """질문 규칙이 없는 연결(작업 밖)도 revise 뒤 형식은 add와 같다."""
    root = copy_example_workspace(tmp_path)
    login = {**question("로그인", kind="credential", keys=KEYS), "optional_keys": [KEYS[1]]}
    add(root, "q1", [login], None, job=None)
    item = unknowns(root)[0]
    with pytest.raises(KnowledgeError) as caught:
        _revise(root, item, changes, None)
    assert word in caught.value.message
    assert unknowns(root)[0]["optional_keys"] == [KEYS[1]]


def test_renew_key_cannot_be_optional(tmp_path: Path) -> None:
    """검수 2 Low: 새 값 키가 선택 키이기도 하면 비워 둔 채 등록되어 쓸 수 없는 값이 남는다 —
    거부."""
    root = copy_example_workspace(tmp_path)
    item = {
        **question("로그인", kind="credential", keys=KEYS),
        "optional_keys": ["login.password"],
        "renew_keys": ["login.password"],
    }
    with pytest.raises(KnowledgeError) as caught:
        add(root, "q1", [item], "entry")
    assert "renew_keys는 필수 키로만" in caught.value.message
    # 필수 키만 새 값 키면 된다
    add(root, "q2", [{**item, "renew_keys": ["login.id"]}], "entry")
    assert unknowns(root)[0]["renew_keys"] == ["login.id"]


def test_renew_keys_added_with_question(tmp_path: Path) -> None:
    root = copy_example_workspace(tmp_path)
    item = {**question("로그인", kind="credential", keys=["login.id"]), "renew_keys": ["login.id"]}
    add(root, "q1", [item], "entry")
    assert unknowns(root)[0]["renew_keys"] == ["login.id"]


def _toggle(root: Path, on: bool) -> None:
    """자동화 정책 블록은 그대로 두고 테스트 계정 스위치만 바꾼다."""
    config = json.loads((root / "kookabug.json").read_text("utf-8"))
    block = config.setdefault("automation", {"format": "kookabug.automation/0"})
    block["test_accounts"] = {"self_create": on}
    (root / "kookabug.json").write_text(json.dumps(config), encoding="utf-8")


def test_policy_sha_ignores_test_accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = copy_example_workspace(tmp_path)
    # 업그레이드만으로 바뀌지 않는다: automation 블록이 없는 워크스페이스(전부 기본값)는 UX14 전 값,
    # 블록이 있는 예제는 UX14 전 모양(test_accounts 없음)의 digest와 같다
    config = json.loads((root / "kookabug.json").read_text("utf-8"))
    bare = {k: v for k, v in config.items() if k != "automation"}
    (root / "kookabug.json").write_text(json.dumps(bare), encoding="utf-8")
    assert rules.policy_sha(Workspace.open(root).automation()) == BEFORE_UX14
    (root / "kookabug.json").write_text(json.dumps(config), encoding="utf-8")
    automation = Workspace.open(root).automation()
    # UX15 `screens`(화면 자동 반영)도 digest 밖이다
    old_shape = {k: v for k, v in automation.items() if k not in ("test_accounts", "screens")}
    assert set(old_shape) == {"format", "auto_repair", "forbidden", "budget"}
    before = rules.policy_sha(automation)
    assert before == hashlib.sha256(canonical_dumps(old_shape).encode("utf-8")).hexdigest()
    _toggle(root, False)
    assert rules.policy_sha(Workspace.open(root).automation()) == before
    _toggle(root, True)
    assert rules.policy_sha(Workspace.open(root).automation()) == before
    # 자동 채택 수(조건 7)는 스위치 전환 뒤에도 같다
    auto = {"kind": "auto", "policy_sha": before, "reverted": None}
    monkeypatch.setattr(rules, "list_adoptions", lambda _root: [auto])
    _toggle(root, False)
    assert rules.count_auto(root, rules.policy_sha(Workspace.open(root).automation())) == 1
    # 자동 채택 판정 키가 바뀌면 digest도 바뀐다 (양성 대조)
    config = json.loads((root / "kookabug.json").read_text("utf-8"))
    config["automation"]["budget"] = {"minutes": 5, "runs": 3}
    (root / "kookabug.json").write_text(json.dumps(config), encoding="utf-8")
    assert rules.policy_sha(Workspace.open(root).automation()) != before
