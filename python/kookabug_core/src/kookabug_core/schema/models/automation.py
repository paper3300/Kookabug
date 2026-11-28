# 생성물 (packages/schema/automation.schema.json → tools/gen_schema.py). 직접 고치지 않는다.

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel


class Profile(RootModel[str]):
    root: Annotated[str, Field(max_length=200, min_length=1)]


class ScopeItem(RootModel[str]):
    root: Annotated[str, Field(pattern="^[^\\\\:]+/$")]


class AutoRepair(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    enabled: bool | None = None
    max_adoptions: Annotated[int | None, Field(ge=0)] = None
    profiles: list[Profile] | None = None
    scope: list[ScopeItem] | None = None


class JobBudget(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    minutes: Annotated[int | None, Field(ge=1)] = None
    runs: Annotated[int | None, Field(ge=1)] = None


class ScreensPolicy(BaseModel):
    """
    UX15: 화면 지도. auto_adopt = 탐색 세션이 저장한 화면을 바로 확정 지도에 반영한다(같은 화면이면 합친다, 사람 승격 확인 없음). 없으면 true. false면 확인 전 후보 → 승격 대화 상자
    """

    model_config = ConfigDict(
        extra="forbid",
    )
    auto_adopt: bool | None = None


class TestAccounts(BaseModel):
    """
    UX14: 테스트 계정. self_create = 개발 서버처럼 새 계정을 바로 만들 수 있으면 Agent가 직접 만든다(kb_test_account_create — 이메일·전화 인증 가입은 하지 않고 묻는다). 없으면 true. false면 사람에게 계정 질문
    """

    model_config = ConfigDict(
        extra="forbid",
    )
    self_create: bool | None = None


class ForbiddenText(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    kind: Literal["text"]
    value: Annotated[str, Field(max_length=200, min_length=1)]


class ForbiddenTarget(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    kind: Literal["target"]
    path: Annotated[str, Field(pattern="^[^\\\\:]+\\.target\\.json$")]


class ForbiddenScreen(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    id: Annotated[str, Field(pattern="^[a-z][a-z0-9_]{0,63}$")]
    kind: Literal["screen"]


class Forbidden(RootModel[ForbiddenText | ForbiddenTarget | ForbiddenScreen]):
    root: Annotated[ForbiddenText | ForbiddenTarget | ForbiddenScreen, Field(title="Forbidden")]


class Automation(BaseModel):
    """
    자동화 정책 kookabug.json#automation (M8 계획 3.4). 사람 전용 쓰기. 빠진 키는 기본값
    """

    model_config = ConfigDict(
        extra="forbid",
    )
    auto_repair: Annotated[AutoRepair | None, Field(title="AutoRepair")] = None
    budget: Annotated[JobBudget | None, Field(title="JobBudget")] = None
    forbidden: list[Forbidden] | None = None
    format: Literal["kookabug.automation/0"]
    screens: Annotated[
        ScreensPolicy | None,
        Field(
            description="UX15: 화면 지도. auto_adopt = 탐색 세션이 저장한 화면을 바로 확정 지도에 반영한다(같은 화면이면 합친다, 사람 승격 확인 없음). 없으면 true. false면 확인 전 후보 → 승격 대화 상자",
            title="ScreensPolicy",
        ),
    ] = None
    test_accounts: Annotated[
        TestAccounts | None,
        Field(
            description="UX14: 테스트 계정. self_create = 개발 서버처럼 새 계정을 바로 만들 수 있으면 Agent가 직접 만든다(kb_test_account_create — 이메일·전화 인증 가입은 하지 않고 묻는다). 없으면 true. false면 사람에게 계정 질문",
            title="TestAccounts",
        ),
    ] = None
