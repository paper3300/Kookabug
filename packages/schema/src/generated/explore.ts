/* 생성물 (packages/schema/*.schema.json → scripts/gen.mjs). 직접 고치지 않는다. */

/**
 * 에이전트 탐색 세션 기록 (screens/_explored/<세션 ID>/explore.json, M7)
 */
export interface Explore {
  /**
   * UX15 자동 반영: 후보 키 → 기록. 반영된 후보 원본은 지우지 않고 남긴다(되돌릴 근거)
   */
  adopted?: {
    [k: string]: ExploreAdopted | undefined;
  };
  agent: {
    client?: string;
    id: string;
  };
  approvals?: ExploreApproval[];
  /**
   * UTC ISO 8601
   */
  ended_at?: string | null;
  format: "kookabug.explore/0";
  goal?: string;
  id: string;
  /**
   * UX16 D1: Agent가 탐색 세션 없이 kb_explore_step(입력)을 불러 자동으로 연 세션 (자유 조작도 지도에 남긴다). 아니면 없다
   */
  implicit?: true;
  max_steps: number;
  /**
   * 승격한 후보 키 → 확정 화면 ID
   */
  promoted?: {
    [k: string]: string | undefined;
  };
  /**
   * UTC ISO 8601
   */
  started_at: string;
  status: "active" | "ended" | "interrupted";
  steps: number;
  title: string;
  window?: string;
}
/**
 * UX15 자동 반영 기록 하나 (후보 키별). 반영하면 id·mode·card_sha·screen_sha, 못 하면 error
 *
 * This interface was referenced by `Explore`'s JSON-Schema
 * via the `definition` "ExploreAdopted".
 */
export interface ExploreAdopted {
  /**
   * UTC ISO 8601
   */
  at: string;
  /**
   * 반영한(또는 실패한) 후보 카드 바이트 sha256
   */
  card_sha?: string;
  error?: string;
  /**
   * content = 내용 문제(판정 조건 없음·자기 판정 실패 등, 다시 저장해야), retry = 파일·경쟁·일시적 문제(다음 지도 열기 때 다시)
   */
  error_kind?: "content" | "retry";
  /**
   * 내용 문제로 반영하지 못한 후보 카드 바이트 sha256 (같은 내용이면 다시 하지 않는다 — 다시 저장하면 다시)
   */
  failed_sha?: string;
  /**
   * 자동 반영이 마지막으로 쓴 판정 target·대표 스크린샷 파일 → sha256. 지금 sha가 다르면(사람이 고침) 같은 키 재저장도 덮지 않는다
   */
  files?: {
    [k: string]: string | undefined;
  };
  id?: string;
  mode?: "new" | "merge" | "update";
  /**
   * 이 후보가 지난번 반영 때 낸 이동 (원문 JSON) — 후보에서 빠진 이동(옮기기·도착 고침)을 확정 화면에서도 빼는 근거
   *
   * @maxItems 400
   */
  moves?: string[];
  /**
   * 자동 반영이 마지막으로 쓴 확정 화면 바이트 sha256 (그 뒤 바뀌었으면 사람·다른 세션이 고친 것)
   */
  screen_sha?: string;
}
/**
 * "이 탐색 동안 허용" 감사 기록 하나 (값 없음)
 *
 * This interface was referenced by `Explore`'s JSON-Schema
 * via the `definition` "ExploreApproval".
 */
export interface ExploreApproval {
  /**
   * 권한 인자 (control은 창 제목)
   */
  arg?: string;
  /**
   * UTC ISO 8601
   */
  at: string;
  scope: "session";
  tool: string;
}
