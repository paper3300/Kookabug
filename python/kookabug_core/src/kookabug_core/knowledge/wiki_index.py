"""위키 본문 찾기·페이지 목록 (UX16 C — 앞 작업이 위키에 남긴 것을 다음 작업이 찾게).

- `search`: `wiki/**/*.md` 줄마다 찾는다(`index.md`·`log.md`는 뺀다 — 자동으로 만드는 목록·이력).
  맞추기 규칙은 지식 항목 찾기와 같다(`fold` — NFKC·공백 제거·대소문자 무시). 같은 페이지는 맞은 줄
  `per_page`개까지, 전체 `limit`곳까지. 파일 이름(경로)에 맞고 본문에 없으면 제목 줄 하나
- `pages`: 페이지 목록(보고 `reports/`·색인·일지 제외)을 최근 수정순으로

링크·정션은 따라가지 않는다. 읽기만 한다.
"""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

__all__ = ["WikiHit", "fold", "pages", "search"]

WIKI: Final = "wiki"
SKIP: Final = frozenset({"index.md", "log.md"})
MAX_BYTES: Final = 1024 * 1024
"""이보다 큰 페이지는 찾지 않는다 (위키는 산문이라 보통 수 KB)."""
SNIPPET_CHARS: Final = 200
PER_PAGE: Final = 3
LIMIT: Final = 20
PAGES_LIMIT: Final = 30


def fold(text: str) -> str:
    """맞추기용 글자: NFKC, 공백 전부 제거, 대소문자 무시 (지식 항목 찾기와 같은 규칙)."""
    folded = unicodedata.normalize("NFKC", text)
    return "".join(folded.split()).casefold()


@dataclass(frozen=True, slots=True)
class WikiHit:
    path: str
    title: str
    line: int
    snippet: str

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "title": self.title, "line": self.line, "snippet": self.snippet}


def _files(root: Path) -> Iterator[tuple[str, Path]]:
    """(`wiki/…` 경로, 파일) — 이름순, 링크·정션 제외."""
    base = root / WIKI
    if not base.is_dir() or base.is_symlink() or base.is_junction():
        return
    for dirpath, dirnames, filenames in os.walk(base):
        here = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if not (here / d).is_symlink() and not (here / d).is_junction()
        )
        for name in sorted(filenames):
            file = here / name
            if not name.casefold().endswith(".md") or file.is_symlink():
                continue
            rel = file.relative_to(base).as_posix()
            if rel.casefold() in SKIP:
                continue
            yield f"{WIKI}/{rel}", file


def _read(file: Path) -> list[str] | None:
    try:
        if file.stat().st_size > MAX_BYTES:
            return None
        return file.read_bytes().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None


def _title(lines: list[str], path: str) -> str:
    for line in lines[:64]:
        if line.startswith("# "):
            return line[2:].strip() or Path(path).stem
    return Path(path).stem


def _snippet(line: str, query: str) -> str:
    text = line.strip()
    if len(text) <= SNIPPET_CHARS:
        return text
    at = text.casefold().find(query.strip().casefold())
    start = 0 if at < 0 else max(0, at - SNIPPET_CHARS // 3)
    cut = text[start : start + SNIPPET_CHARS]
    return ("…" if start > 0 else "") + cut + ("…" if start + SNIPPET_CHARS < len(text) else "")


def search(
    root: Path,
    query: str,
    *,
    per_page: int = PER_PAGE,
    limit: int = LIMIT,
    safe: Callable[[str], bool] | None = None,
) -> tuple[list[WikiHit], bool]:
    """(맞은 곳들, 잘림). `safe`가 False인 줄은 글 대신 고정 문구로 준다(자리는 알린다)."""
    needle = fold(query)
    hits: list[WikiHit] = []
    truncated = False
    if not needle:
        return hits, truncated
    for path, file in _files(root):
        lines = _read(file)
        if lines is None:
            continue
        title = _title(lines, path)
        found = [(i + 1, line) for i, line in enumerate(lines) if needle in fold(line)]
        if not found and needle in fold(path):
            first = next((i for i, line in enumerate(lines) if line.strip()), 0)
            found = [(first + 1, lines[first] if lines else title)]
        for number, line in found[:per_page]:
            if len(hits) >= limit:
                return hits, True
            snippet = _snippet(line, query)
            if safe is not None and not safe(snippet):
                snippet = (
                    "(Kookabug 자격 증명이 들어 있어 글을 생략 — kb_wiki_read로도 읽을 수 없다)"
                )
            hits.append(WikiHit(path, title, number, snippet))
    return hits, truncated


def pages(root: Path, *, limit: int = PAGES_LIMIT) -> dict[str, Any]:
    """`{total, pages: [{path, title, modified}], reports}` — 최근 수정순 `limit`개. 보고
    (`reports/`)는 수만 센다."""
    found: list[tuple[float, str, Path]] = []
    reports = 0
    for path, file in _files(root):
        if path.casefold().startswith(f"{WIKI}/reports/"):
            reports += 1
            continue
        try:
            found.append((file.stat().st_mtime, path, file))
        except OSError:
            continue
    found.sort(key=lambda item: (-item[0], item[1]))
    listed: list[dict[str, Any]] = []
    for mtime, path, file in found[:limit]:
        lines = _read(file) or []
        listed.append(
            {
                "path": path,
                "title": _title(lines, path),
                "modified": datetime.fromtimestamp(mtime, UTC)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"),
            }
        )
    return {"total": len(found), "pages": listed, "reports": reports}
