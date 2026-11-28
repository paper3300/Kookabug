"""플레이북 배포 (M8 계획 3.10) — 설치본 패키지 데이터, 필수 규칙 문장 몇 개만 검사."""

from __future__ import annotations

from pathlib import Path

import pytest

from kb_testing import packaging as pk
from kookabug_core import playbooks


def test_playbooks_mention_required_rules() -> None:
    assert set(playbooks.versions()) == set(playbooks.NAMES)
    every = {name: playbooks.load(name) for name in playbooks.NAMES}
    for name, book in every.items():
        assert book.version >= 1 and "core" in book.tools, name
    for name in ("init", "followup", "entry", "triage", "repair", "explore", "author", "lint"):
        body = every[name].body
        assert "kb_report_note" in body, name  # 요약 글은 이 도구로만
        assert "ask = deny" in body, name
    for name in ("triage", "repair"):
        body = every[name].body
        assert "kb_adopt_request" in body and "kb_case_open" in body, name
        assert "은폐 금지" in body, name  # 버그 은폐 금지 (KB문서 3장 4, 8장)
        assert "resolved" in body and "closed" in body, name  # 사건을 닫지 않는다
    # 작업 허용 범위의 control (9장 R0·R7): 직접 입력은 탐침용 — 닫기·채택 근거가 아님을 적는다
    for name in ("triage", "repair", "explore", "init", "followup", "entry", "author"):
        assert "control" in every[name].tools, name
        body = every[name].body
        assert "탐침용" in body and "채택 근거로 쓸 수 없다" in body, name
        assert "Kookabug가 고른 실행만" in body, name
    for name in ("lint", "probe"):
        assert "control" not in every[name].tools, name  # 양성 대조: 입력이 필요 없는 플레이북
    assert "kb_project_info" in every["probe"].body
    # UX2: 원본은 Kookabug 도구로만 읽는다 (워크스페이스 밖 원본도), 이어 하기는 답 읽기 → 제안
    for name in ("init", "followup"):
        body = every[name].body
        assert "kb_source_list" in body and "kb_source_read" in body, name
    followup = every["followup"]
    assert followup.tools == every["init"].tools
    assert "kb_setting_propose" in followup.body and "answered" in followup.body
    assert "재귀 금지" in followup.body
    # UX5: Init·이어 하기는 시작할 수 있을 만큼만 — 실행·종료 서브그래프, 깊은 기능 지도·로그인 없음
    for name in ("init", "followup"):
        body = every[name].body
        assert "게임 실행" in body and "게임 종료" in body, name
        assert "subgraphs/common/" in body and "kb_run_start" in body, name
        assert "기능 지도" in body and "하지 않는다" in body, name
        # 사람 질문 대신 막힘 보고 (보충 2)
        assert "question_limit" in body and "needs_info" in body, name
        assert "모르는 것" in body and "시도한 것과 결과" in body, name
    init = every["init"].body
    assert "로그인" in init and "다음 단계" in init
    assert "4. 기능 지도" not in init  # 옛 4단계 기능 지도 탐색이 빠졌다
    entry = every["entry"]
    assert entry.tools == every["init"].tools
    assert "게임 접속" in entry.body and "subgraphs/common/game_enter.graph.json" in entry.body
    assert '"credential"' in entry.body and "secret_keys" in entry.body and "$secret" in entry.body
    assert "다음: 기능 테스트 만들기" in entry.body and "이어서 진행" in entry.body
    # 보충 1: 먼저 직접 알아본다 (형식 검사 수준)
    for name in ("init", "followup", "entry"):
        assert "먼저 직접 알아본다" in every[name].body, name
    assert playbooks.versions()["init"] >= 5 and playbooks.versions()["followup"] >= 3
    # UX7: entry는 지도 먼저(한 세션 걷기) → 서브그래프는 마지막(붙여 실행으로 고치고 보통 실행
    # 1번), 계정은 게임을 켜기 전에도 묻고 작업이 살아 있는 채로 기다린다. 단계마다 진행을 남긴다
    body = entry.body
    words = (
        "kb_explore_step", "kb_question_wait", "attach: true", "from_node", "@game",
        "kb_job_progress", "headline", "보통 실행 1번", "그래프를 돌리지 않는다",
    )  # fmt: skip
    for word in words:
        assert word in body, word
    assert playbooks.versions()["entry"] >= 2 and playbooks.versions()["explore"] >= 3
    # UX8: 게임은 한 번만 띄우고 @game 기다림으로 따라간다, 로그인 칸은 클릭+secret 한 걸음,
    # 붙여 실행 먼저, 실행은 kb_run_status{wait_ms}로 기다린다
    assert playbooks.versions()["entry"] >= 3
    for word in ("다시 띄우지 않는다", "select_all", "클릭+입력 한 걸음", "wait_ms` 60000"):
        assert word in body, word
    # UX9: 처음부터 확인 실행이 실패하면 처음부터 다시 돌리며 고치지 않는다 — 다시 켠 게임에
    # 붙여 실행으로 실패 지점까지 보내고 실패한 노드부터 고친다, 처음부터는 마지막 한 번
    assert playbooks.versions()["entry"] >= 4 and playbooks.versions()["init"] >= 7
    for word in ("처음부터 다시 돌리며 고치지 않는다", "실패한 노드부터", "마지막 확인 한 번만"):
        assert word in body, word
    # UX12 2c: 게임 실행·종료 서브그래프는 붙여 실행이 건너뛴다(attach_skips) — init은 보통 실행으로
    # 확인하고, 게임 종료는 process를 비운다. 2a: 앱에서 띄운 게임은 reused
    assert playbooks.versions()["init"] >= 9 and playbooks.versions()["entry"] >= 7
    init_body = every["init"].body
    for word in ("attach_skips", "보통 실행", "`process`를 비운다", "reused"):
        assert word in init_body, word
    assert "attach_skips" in body and "보통 실행으로 확인한다" in body
    # UX13: 게임은 하나만(실행이 정리) — init·entry, 계정 질문의 선택 키 — entry
    assert playbooks.versions()["init"] >= 10 and playbooks.versions()["entry"] >= 8
    for text in (init_body, body):
        assert "게임은 하나만" in text and "kb_app_launch" in text
    for word in ("optional_keys", "실제 칸에 맞춰", "missing_keys", "allow_multiple"):
        assert word in body, word
    # UX14: 계정은 등록된 키 → 직접 만들기 → 질문 순서, 캐릭터 두 갈래, 보고·environment.md
    for word in (
        "kb_test_account_create",
        "test_accounts.self_create",
        "질문 전에 직접 만들어 본다",
        "이메일·전화·실명 인증",
        "운영(라이브) 서버",
        "두 갈래를 다 넣는다",
        "새 계정을 바로 만들 수 있다",
        "비밀번호 값은 적지 않는다",
        "renew_keys",
    ):
        assert word in body, word
    assert body.index("이미 등록된 키가 있으면") < body.index("질문 전에 직접 만들어 본다")
    assert body.index("질문 전에 직접 만들어 본다") < body.index("안 되면 테스트 계정 질문")
    assert "자동 가입 근거" in init_body and "만들지도 않는다" in init_body
    assert "kb_explore_step" in every["explore"].body and "attach" in every["explore"].body
    # UX15: 저장한 화면은 지도에 바로 (사람 승격을 기다리지 않음), 팝업 닫는 길, 같은 입력의 조건
    versions = playbooks.versions()
    assert versions["explore"] >= 5 and versions["entry"] >= 9 and versions["init"] >= 11
    explore = every["explore"].body
    for text in (explore, body, init_body):
        assert "지도에 바로 반영된다" in text and "사람 승격을 기다리거나" in text
    for text in (explore, body):
        assert "닫는 이동" in text and "다른 키로 저장한다" in text and "note" in text
    # UX15 검수 1 High: 다른 화면에 기존 확정 ID를 키로 쓰지 않는다
    assert versions["explore"] >= 6 and "기존 확정 화면 ID" in explore
    for name in ("init", "followup", "explore"):
        assert "kb_job_progress" in every[name].body, name
    # UX16: 실행은 wait_ms 600000 한 번(폴링 금지), 키 입력, 지식·위키 먼저, 자유 조작도 지도에,
    # 준비 실행 뒤 게임 유지, 서버 닿는지 확인
    assert versions["explore"] >= 7 and versions["entry"] >= 10 and versions["init"] >= 12
    for text in (explore, body, init_body):
        assert "wait_ms` 600000" in text and "kb_run_events` 폴링" in text
    for text in (explore, body):
        assert 'method: "keys"' in text and "kb_knowledge_search" in text
        assert "keep_game: true" in text
    assert "자동 기록 세션" in explore and "unknown_screen" in explore
    assert "core.net.reachable" in body and '"environment"' in body
    assert "foreign_game_process" in body
    # UX16 2라운드: keep_game 안내를 한쪽으로 — keep_game 없이 돌린 실행의 게임만 끝나면 꺼지고
    # 그때만 kb_app_launch로 다시 띄운다. kb_input_* 뒤 출발 판별, 자동 세션 예산 소진은 새로 연다
    assert versions["explore"] >= 8 and versions["entry"] >= 11 and versions["init"] >= 13
    for text in (body, init_body):
        assert "`keep_game` 없이 돌린 실행의 게임은 끝나면 꺼진다" in text
        assert "그 실행의 게임은 실행이 끝나면 꺼진다" not in text
        assert "실행이 띄운 게임은 실행이 끝나면 꺼진다" not in text
    assert "keep_game: true" in init_body
    assert "그 실행의 게임은 실행이 끝나며 꺼지므로" not in body
    assert "입력 직전 화면을 판별해 출발로" in explore and "explore_session.replaced" in explore
    # 허용 목록 밖 이름 (경로 조각으로 다른 파일을 읽지 못한다)
    for bad in ("../README", "init.md", "wiki", ""):
        with pytest.raises(playbooks.PlaybookError):
            playbooks.load(bad)


@pytest.mark.packaging
def test_packaged_in_install(tmp_path: Path) -> None:
    core = pk.build_dists(pk.REPO_ROOT / "python" / "kookabug_core", tmp_path / "dist-core")
    files = core.wheel_files()
    for name in playbooks.NAMES:
        assert f"kookabug_core/playbooks/{name}.md" in files
    assert "kookabug_core/playbooks/__init__.py" in files
