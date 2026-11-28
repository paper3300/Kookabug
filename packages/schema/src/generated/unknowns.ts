/* 생성물 (packages/schema/*.schema.json → scripts/gen.mjs). 직접 고치지 않는다. */

/**
 * 미지수 knowledge/unknowns.json (M8 계획 3.2). 답은 사람 전용 unknowns.answer만
 */
export interface Unknowns {
  format: "kookabug.unknowns/0";
  history?: Unknown[];
  revision: number;
  unknowns: Unknown[];
}
/**
 * This interface was referenced by `Unknowns`'s JSON-Schema
 * via the `definition` "Unknown".
 */
export interface Unknown {
  answer?: UnknownAnswer | null;
  blocks?: string[];
  how?: string;
  human_only: boolean;
  id: string;
  /**
   * UX5: 질문 종류. credential = 테스트 계정이 필요함 (글 답 없이 사람이 비밀값을 등록한다, 값은 남지 않는다). 없으면 question
   */
  kind?: "question" | "credential";
  /**
   * UX13 credential: secret_keys 중 있으면 쓰는(선택) 키 — 사람이 비워 두고 등록할 수 있다. 나머지 키는 필수. 없으면 전부 필수(옛 질문)
   *
   * @maxItems 10
   */
  optional_keys?:
    | []
    | [string]
    | [string, string]
    | [string, string, string]
    | [string, string, string, string]
    | [string, string, string, string, string]
    | [string, string, string, string, string, string]
    | [string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string, string, string];
  /**
   * @maxItems 20
   */
  options?:
    | []
    | [string]
    | [string, string]
    | [string, string, string]
    | [string, string, string, string]
    | [string, string, string, string, string]
    | [string, string, string, string, string, string]
    | [string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string, string, string, string]
    | [
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string
      ]
    | [
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string
      ]
    | [
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string
      ]
    | [
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string
      ]
    | [
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string
      ]
    | [
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string
      ]
    | [
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string
      ]
    | [
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string
      ]
    | [
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string,
        string
      ];
  question: string;
  /**
   * UX14 credential: 저장된 값이 있어도 쓸 수 없어 새 값을 받아야 하는 키 (Agent가 직접 만들었지만 로그인에 실패한 키 등). secret_keys 안. 등록 화면은 이 키에 새 값이 있어야 등록이 켜진다
   *
   * @maxItems 10
   */
  renew_keys?:
    | []
    | [string]
    | [string, string]
    | [string, string, string]
    | [string, string, string, string]
    | [string, string, string, string, string]
    | [string, string, string, string, string, string]
    | [string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string, string, string];
  rev: number;
  /**
   * UX5 credential: Agent가 쓸 비밀값 키 이름 제안 ({"$secret": 키}). 값이 아니다
   *
   * @maxItems 10
   */
  secret_keys?:
    | []
    | [string]
    | [string, string]
    | [string, string, string]
    | [string, string, string, string]
    | [string, string, string, string, string]
    | [string, string, string, string, string, string]
    | [string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string, string]
    | [string, string, string, string, string, string, string, string, string, string];
  source?: string | null;
  state: "answered" | "dropped" | "open";
}
export interface UnknownAnswer {
  at: string;
  /**
   * human = 사람이 답함. agent = UX14: Agent가 테스트 계정을 직접 만들어 credential 질문을 닫음(그 경우만)
   */
  by: "agent" | "human";
  text: string;
}
