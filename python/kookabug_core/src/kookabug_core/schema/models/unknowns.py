# 생성물 (packages/schema/unknowns.schema.json → tools/gen_schema.py). 직접 고치지 않는다.

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel


class UnknownAnswer(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    at: Annotated[str, Field(max_length=40, min_length=1)]
    by: Annotated[
        Literal["agent", "human"],
        Field(
            description="human = 사람이 답함. agent = UX14: Agent가 테스트 계정을 직접 만들어 credential 질문을 닫음(그 경우만)"
        ),
    ]
    text: Annotated[str, Field(max_length=4000, min_length=1)]


class Block(RootModel[str]):
    root: Annotated[str, Field(max_length=200, min_length=1)]


class OptionalKey(RootModel[str]):
    root: Annotated[
        str,
        Field(max_length=128, min_length=1, pattern="^[A-Za-z0-9_]+(\\.[A-Za-z0-9_]+)*$"),
    ]


class Option(RootModel[str]):
    root: Annotated[str, Field(max_length=200, min_length=1)]


class RenewKey(RootModel[str]):
    root: Annotated[
        str,
        Field(max_length=128, min_length=1, pattern="^[A-Za-z0-9_]+(\\.[A-Za-z0-9_]+)*$"),
    ]


class SecretKey(RootModel[str]):
    root: Annotated[
        str,
        Field(max_length=128, min_length=1, pattern="^[A-Za-z0-9_]+(\\.[A-Za-z0-9_]+)*$"),
    ]


class Source(RootModel[str]):
    root: Annotated[str, Field(pattern="^sources:[A-Za-z0-9_.-]{1,64}$")]


class Unknown(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    answer: UnknownAnswer | None = None
    blocks: list[Block] | None = None
    how: Annotated[str | None, Field(max_length=4000, min_length=1)] = None
    human_only: bool
    id: Annotated[str, Field(pattern="^u-[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$")]
    kind: Annotated[
        Literal["question", "credential"] | None,
        Field(
            description="UX5: 질문 종류. credential = 테스트 계정이 필요함 (글 답 없이 사람이 비밀값을 등록한다, 값은 남지 않는다). 없으면 question"
        ),
    ] = None
    optional_keys: Annotated[
        list[OptionalKey] | None,
        Field(
            description="UX13 credential: secret_keys 중 있으면 쓰는(선택) 키 — 사람이 비워 두고 등록할 수 있다. 나머지 키는 필수. 없으면 전부 필수(옛 질문)",
            max_length=10,
        ),
    ] = None
    options: Annotated[list[Option] | None, Field(max_length=20)] = None
    question: Annotated[str, Field(max_length=4000, min_length=1)]
    renew_keys: Annotated[
        list[RenewKey] | None,
        Field(
            description="UX14 credential: 저장된 값이 있어도 쓸 수 없어 새 값을 받아야 하는 키 (Agent가 직접 만들었지만 로그인에 실패한 키 등). secret_keys 안. 등록 화면은 이 키에 새 값이 있어야 등록이 켜진다",
            max_length=10,
        ),
    ] = None
    rev: Annotated[int, Field(ge=1)]
    secret_keys: Annotated[
        list[SecretKey] | None,
        Field(
            description='UX5 credential: Agent가 쓸 비밀값 키 이름 제안 ({"$secret": 키}). 값이 아니다',
            max_length=10,
        ),
    ] = None
    source: Source | None = None
    state: Literal["answered", "dropped", "open"]


class Unknowns(BaseModel):
    """
    미지수 knowledge/unknowns.json (M8 계획 3.2). 답은 사람 전용 unknowns.answer만
    """

    model_config = ConfigDict(
        extra="forbid",
    )
    format: Literal["kookabug.unknowns/0"]
    history: list[Unknown] | None = None
    revision: Annotated[int, Field(ge=0)]
    unknowns: list[Unknown]
