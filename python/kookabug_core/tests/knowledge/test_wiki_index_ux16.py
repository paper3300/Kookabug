"""UX16 C: 위키 본문 찾기·페이지 목록 (`knowledge.wiki_index`)."""

from __future__ import annotations

import os
from pathlib import Path

from kookabug_core.knowledge import wiki_index


def page(root: Path, rel: str, text: str, mtime: float | None = None) -> Path:
    path = root / "wiki" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def test_search_lines_case_space_and_per_page(tmp_path: Path) -> None:
    page(
        tmp_path,
        "features/clan.md",
        "# 클랜 기능\n\n가입 팝업은 확인 버튼.\nLevel 치트: `cheat.SetLevel 30`\n"
        "레 벨 올리기 다시\nLEVEL 함정 하나\nlevel 넷째 줄\n",
    )
    page(tmp_path, "environment.md", "# 환경\n콘솔은 키 입력만 받는다 (level 무관)\n")
    page(tmp_path, "index.md", "level 은 색인이라 빼야 한다\n")
    page(tmp_path, "log.md", "level 이력도 뺀다\n")
    hits, more = wiki_index.search(tmp_path, " LeVeL ")
    by_page = [(h.path, h.line) for h in hits]
    # 같은 페이지는 3줄까지, index·log 제외, 줄 번호는 1부터
    assert by_page == [
        ("wiki/environment.md", 2),
        *[("wiki/features/clan.md", n) for n in (4, 6, 7)],
    ]
    assert not more
    assert hits[1].title == "클랜 기능" and hits[0].title == "환경"
    assert hits[1].snippet == "Level 치트: `cheat.SetLevel 30`"
    # 공백 무시: "레벨"이 "레 벨" 줄에도 맞는다
    assert [h.line for h in wiki_index.search(tmp_path, "레벨")[0]] == [5]


def test_search_limit_path_match_and_title_fallback(tmp_path: Path) -> None:
    for i in range(5):
        page(tmp_path, f"p{i}.md", "alpha\n" * 5)
    hits, more = wiki_index.search(tmp_path, "alpha", per_page=2, limit=7)
    assert len(hits) == 7 and more
    # 제목 줄이 없으면 파일 이름, 파일 이름에만 맞으면 첫 글 줄 하나
    page(tmp_path, "features/guild.md", "\n본문에는 다른 말\n")
    [hit] = wiki_index.search(tmp_path, "guild")[0]
    assert (hit.path, hit.title, hit.line, hit.snippet) == (
        "wiki/features/guild.md",
        "guild",
        2,
        "본문에는 다른 말",
    )


def test_search_long_line_snippet_and_safe(tmp_path: Path) -> None:
    page(tmp_path, "long.md", "가" * 300 + " needle " + "나" * 300 + "\n토큰 needle 줄\n")
    hits, _ = wiki_index.search(tmp_path, "needle", safe=lambda text: "토큰" not in text)
    assert "needle" in hits[0].snippet and hits[0].snippet.startswith("…")
    assert len(hits[0].snippet) <= wiki_index.SNIPPET_CHARS + 2
    assert "토큰" not in hits[1].snippet and "생략" in hits[1].snippet


def test_search_no_wiki_folder(tmp_path: Path) -> None:
    assert wiki_index.search(tmp_path, "x") == ([], False)
    assert wiki_index.pages(tmp_path) == {"total": 0, "pages": [], "reports": 0}


def test_pages_recent_first_with_limit(tmp_path: Path) -> None:
    page(tmp_path, "old.md", "# 오래된 페이지\n", mtime=1_700_000_000)
    page(tmp_path, "features/new.md", "# 새 페이지\n", mtime=1_800_000_000)
    page(tmp_path, "mid.md", "제목 없음\n", mtime=1_750_000_000)
    page(tmp_path, "index.md", "# 색인\n", mtime=1_900_000_000)
    page(tmp_path, "reports/r1.md", "# 보고\n", mtime=1_900_000_000)
    got = wiki_index.pages(tmp_path, limit=2)
    assert got["total"] == 3 and got["reports"] == 1
    assert [(p["path"], p["title"]) for p in got["pages"]] == [
        ("wiki/features/new.md", "새 페이지"),
        ("wiki/mid.md", "mid"),
    ]
    assert got["pages"][0]["modified"].endswith("Z") and "." in got["pages"][0]["modified"]
