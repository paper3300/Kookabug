// UX14 A2: 자동화 정책 화면의 "테스트 계정 직접 만들기" 칸 — 켬·끔이 kookabug.json automation 블록에 그대로 들어간다
import { describe, expect, test } from "vitest";
import { ACCOUNTS_TEXT, SCREENS_TEXT, automationBlock } from "./Step7Automation";

const POLICY = {
  repair: true,
  scope: ["tests/"],
  forbidden: [],
  minutes: 60,
  runs: 30,
  cheats: true,
  categories: [],
  accounts: true,
  screens: true,
  repairRest: { max_adoptions: 20 },
};

describe("화면 지도 바로 반영 (UX15)", () => {
  test("켬·끔이 screens.auto_adopt로 저장된다", () => {
    expect(automationBlock(POLICY).screens).toEqual({ auto_adopt: true });
    expect(automationBlock({ ...POLICY, screens: false }).screens).toEqual({ auto_adopt: false });
    expect(SCREENS_TEXT).toContain("사람이 쓴 화면·이동은 지우거나 덮지 않아요");
  });
});

describe("테스트 계정 직접 만들기", () => {
  test("켬·끔이 test_accounts.self_create로 저장된다", () => {
    expect(automationBlock(POLICY).test_accounts).toEqual({ self_create: true });
    expect(automationBlock({ ...POLICY, accounts: false }).test_accounts).toEqual({ self_create: false });
    expect(automationBlock(POLICY).auto_repair).toEqual({ max_adoptions: 20, enabled: true, scope: ["tests/"] });
  });

  test("설명은 인증이 필요한 가입은 묻는다고 알린다", () => {
    expect(ACCOUNTS_TEXT).toContain("Agent가 테스트 계정을 직접 만듭니다");
    expect(ACCOUNTS_TEXT).toContain("이메일·전화 인증이 필요한 가입은 하지 않고 물어봅니다");
  });
});
