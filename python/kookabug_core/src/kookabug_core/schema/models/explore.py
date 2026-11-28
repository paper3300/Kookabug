# 생성물 (packages/schema/explore.schema.json → tools/gen_schema.py). 직접 고치지 않는다.

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class Agent(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    client: Annotated[str | None, Field(max_length=200)] = None
    id: Annotated[str, Field(max_length=200, min_length=1)]


type PromotedAdditionalProperty = Annotated[str, Field(max_length=128, pattern="^[^/\\\\]+$")]


class ExploreAdopted(BaseModel):
    """
    UX15 자동 반영 기록 하나 (후보 키별). 반영하면 id·mode·card_sha·screen_sha, 못 하면 error
    """

    model_config = ConfigDict(
        extra="forbid",
    )
    at: Annotated[str, Field(description="UTC ISO 8601")]
    card_sha: Annotated[
        str | None, Field(description="반영한(또는 실패한) 후보 카드 바이트 sha256")
    ] = None
    error: Annotated[str | None, Field(max_length=1000)] = None
    error_kind: Annotated[
        Literal["content", "retry"] | None,
        Field(
            description="content = 내용 문제(판정 조건 없음·자기 판정 실패 등, 다시 저장해야), retry = 파일·경쟁·일시적 문제(다음 지도 열기 때 다시)"
        ),
    ] = None
    failed_sha: Annotated[
        str | None,
        Field(
            description="내용 문제로 반영하지 못한 후보 카드 바이트 sha256 (같은 내용이면 다시 하지 않는다 — 다시 저장하면 다시)"
        ),
    ] = None
    files: Annotated[
        dict[str, str] | None,
        Field(
            description="자동 반영이 마지막으로 쓴 판정 target·대표 스크린샷 파일 → sha256. 지금 sha가 다르면(사람이 고침) 같은 키 재저장도 덮지 않는다"
        ),
    ] = None
    id: Annotated[str | None, Field(max_length=128, pattern="^[^/\\\\]+$")] = None
    mode: Literal["new", "merge", "update"] | None = None
    moves: Annotated[
        list[str] | None,
        Field(
            description="이 후보가 지난번 반영 때 낸 이동 (원문 JSON) — 후보에서 빠진 이동(옮기기·도착 고침)을 확정 화면에서도 빼는 근거",
            max_length=400,
        ),
    ] = None
    screen_sha: Annotated[
        str | None,
        Field(
            description="자동 반영이 마지막으로 쓴 확정 화면 바이트 sha256 (그 뒤 바뀌었으면 사람·다른 세션이 고친 것)"
        ),
    ] = None


class ExploreApproval(BaseModel):
    """
    "이 탐색 동안 허용" 감사 기록 하나 (값 없음)
    """

    model_config = ConfigDict(
        extra="forbid",
    )
    arg: Annotated[
        str | None, Field(description="권한 인자 (control은 창 제목)", max_length=200)
    ] = None
    at: Annotated[str, Field(description="UTC ISO 8601")]
    scope: Literal["session"]
    tool: Annotated[str, Field(max_length=64, min_length=1)]


class Explore(BaseModel):
    """
    에이전트 탐색 세션 기록 (screens/_explored/<세션 ID>/explore.json, M7)
    """

    model_config = ConfigDict(
        extra="forbid",
    )
    adopted: Annotated[
        dict[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")], ExploreAdopted]
        | None,
        Field(
            description="UX15 자동 반영: 후보 키 → 기록. 반영된 후보 원본은 지우지 않고 남긴다(되돌릴 근거)"
        ),
    ] = None
    agent: Agent
    approvals: list[ExploreApproval] | None = None
    ended_at: Annotated[str | None, Field(description="UTC ISO 8601")] = None
    format: Literal["kookabug.explore/0"]
    goal: Annotated[str | None, Field(max_length=1000)] = None
    id: Annotated[str, Field(pattern="^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")]
    implicit: Annotated[
        Literal[True] | None,
        Field(
            description="UX16 D1: Agent가 탐색 세션 없이 kb_explore_step(입력)을 불러 자동으로 연 세션 (자유 조작도 지도에 남긴다). 아니면 없다"
        ),
    ] = None
    max_steps: Annotated[int, Field(ge=1, le=1000)]
    promoted: Annotated[
        dict[
            Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")],
            PromotedAdditionalProperty,
        ]
        | None,
        Field(description="승격한 후보 키 → 확정 화면 ID"),
    ] = None
    started_at: Annotated[str, Field(description="UTC ISO 8601")]
    status: Literal["active", "ended", "interrupted"]
    steps: Annotated[int, Field(ge=0)]
    title: Annotated[str, Field(max_length=200, min_length=1)]
    window: Annotated[str | None, Field(max_length=200)] = None
