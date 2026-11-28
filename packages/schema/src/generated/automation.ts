/* 생성물 (packages/schema/*.schema.json → scripts/gen.mjs). 직접 고치지 않는다. */

/**
 * This interface was referenced by `Automation`'s JSON-Schema
 * via the `definition` "Forbidden".
 */
export type Forbidden = ForbiddenText | ForbiddenTarget | ForbiddenScreen;

/**
 * 자동화 정책 kookabug.json#automation (M8 계획 3.4). 사람 전용 쓰기. 빠진 키는 기본값
 */
export interface Automation {
  auto_repair?: AutoRepair;
  budget?: JobBudget;
  forbidden?: Forbidden[];
  format: "kookabug.automation/0";
  screens?: ScreensPolicy;
  test_accounts?: TestAccounts;
}
export interface AutoRepair {
  enabled?: boolean;
  max_adoptions?: number;
  profiles?: string[] | null;
  scope?: string[];
}
export interface JobBudget {
  minutes?: number;
  runs?: number;
}
export interface ForbiddenText {
  kind: "text";
  value: string;
}
export interface ForbiddenTarget {
  kind: "target";
  path: string;
}
export interface ForbiddenScreen {
  id: string;
  kind: "screen";
}
/**
 * UX15: 화면 지도. auto_adopt = 탐색 세션이 저장한 화면을 바로 확정 지도에 반영한다(같은 화면이면 합친다, 사람 승격 확인 없음). 없으면 true. false면 확인 전 후보 → 승격 대화 상자
 */
export interface ScreensPolicy {
  auto_adopt?: boolean;
}
/**
 * UX14: 테스트 계정. self_create = 개발 서버처럼 새 계정을 바로 만들 수 있으면 Agent가 직접 만든다(kb_test_account_create — 이메일·전화 인증 가입은 하지 않고 묻는다). 없으면 true. false면 사람에게 계정 질문
 */
export interface TestAccounts {
  self_create?: boolean;
}
