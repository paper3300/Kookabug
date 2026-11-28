// UX15 화면 지도: 같은 두 카드 사이 이동은 선 하나(이름표 "… 외 N", 고르면 속성 탭에 전부), 반대 방향 선은 휘게,
// 같은 입력이 다른 도착으로도 가면 ⚠, 자동 반영·반영 못 함 표시
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, test } from "vitest";
import { MapEdges } from "./ScreenMapTab";
import { cardMeta, edgeGroups, edgeKey, EDGE_BEND, moveLine, type MapEdge, type ScreenMap } from "./mapStore";
import { card } from "./map.testutil";
import { adoptErrorText, ScreenPropsView, ScreenSidebarView } from "./ScreenSidebar";

const explored = [{ kind: "explored", session: "s1" }];

function edge(over: Partial<MapEdge> & { from: string; to: string | null; label: string }): MapEdge {
  return { via: { click: { element: over.label } }, status: "tried", sources: explored, ...over } as MapEdge;
}

const EDGES: MapEdge[] = [
  edge({ from: "title", to: "popup", label: "touch_area", merged: 1 }),
  edge({ from: "title", to: "popup", label: "점 클릭", via: { click: { point: [0.1, 0.2] } } }),
  edge({ from: "popup", to: "title", label: "cancel", status: "untried" }),
  edge({ from: "popup", to: "logged", label: "confirm", branch: "unexplained" }),
  edge({ from: "popup", to: "title", label: "점 클릭", via: { click: { point: [0.5, 0.5] } }, branch: "unexplained" }),
  edge({ from: "logged", to: "select", label: "touch", branch: "noted", note: "캐릭터가 있는 계정" }),
  edge({ from: "logged", to: null, label: "logout", status: "untried" }),
];

const MAP: ScreenMap = {
  revision: "r",
  start: "title",
  screens: [
    card({ node: "title", id: "title", title: "타이틀", auto: [{ session: "s1", key: "title", mode: "new" }] }),
    card({ node: "popup", id: "popup", title: "로그인 팝업", branches: 1 }),
    card({ node: "logged", id: "logged", title: "로그인된 타이틀" }),
    card({ node: "select", id: "select", title: "캐릭터 선택" }),
  ],
  edges: EDGES,
  sessions: [],
  merges: [],
} as unknown as ScreenMap;

describe("선 묶음 (D)", () => {
  test("같은 출발·도착은 하나, 이름표는 가 본 이동 + 외 N, 도착 없는 이동은 선 없음", () => {
    const groups = edgeGroups(EDGES);
    expect(groups.map((g) => [g.key, g.label, g.edges.length])).toEqual([
      [edgeKey("title", "popup"), "touch_area 외 1", 2],
      [edgeKey("popup", "title"), "점 클릭 외 1", 2],
      [edgeKey("popup", "logged"), "confirm", 1],
      [edgeKey("logged", "select"), "touch", 1],
    ]);
    const back = groups[1]!;
    expect(back.status).toBe("tried"); // 가 본 이동이 하나라도 있으면 가 본 선
    expect(back.branch).toBe("unexplained");
    // 반대 방향 선은 서로 다른 쪽으로 휜다
    expect(groups[0]!.bend).toBe(-EDGE_BEND);
    expect(back.bend).toBe(EDGE_BEND);
    expect(groups[2]!.bend).toBe(0);
    expect(groups[3]!.branch).toBe("noted");
  });

  test("렌더: 선·이름표가 묶음마다 하나, 도착 여럿은 ⚠와 data-branch", () => {
    const positions = new Map([
      ["title", { x: 0, y: 0 }],
      ["popup", { x: 300, y: 0 }],
      ["logged", { x: 600, y: 0 }],
      ["select", { x: 900, y: 0 }],
    ]);
    const html = renderToStaticMarkup(
      <MapEdges groups={edgeGroups(EDGES)} positions={positions} selected={null} selectedEdge={edgeKey("title", "popup")} size={{ width: 1200, height: 400 }} />,
    );
    expect(html.match(/data-part="map-edge"/g)).toHaveLength(4);
    expect(html.match(/data-part="map-edge-label"/g)).toHaveLength(4);
    expect(html).toContain("touch_area 외 1");
    expect(html).toContain('data-count="2"');
    expect(html).toMatch(/data-branch="unexplained"[^>]*>⚠ 점 클릭 외 1/);
    expect(html).toMatch(/data-branch="noted"[^>]*>touch</);
    expect(html).toMatch(/data-selected="true"[^>]*>touch_area 외 1/);
  });

  test("선을 고르면 속성 탭에 그 두 카드 사이 이동 전부", () => {
    const html = renderToStaticMarkup(<ScreenPropsView map={MAP} selected={null} selectedEdge={edgeKey("popup", "title")} />);
    expect(html).toContain('data-part="map-edge-props"');
    expect(html).toContain("로그인 팝업 → 타이틀 · 이동 2");
    expect(html.match(/data-part="map-move"/g)).toHaveLength(2);
    expect(html).toContain("cancel (아직 안 가 봄)");
    expect(html).toContain("같은 입력이 다른 화면으로도 감 — 조건 없음");
  });

  test("이동 한 줄: 합친 점 클릭·조건 note", () => {
    expect(moveLine(EDGES[0]!)).toBe("touch_area · 점 클릭 1개 합침");
    expect(moveLine(EDGES[5]!)).toBe("touch · 조건에 따라 다른 화면 · 캐릭터가 있는 계정");
  });
});

describe("자동 반영 표시 (A4)", () => {
  test("카드 글자·속성 탭 출처·나가는 이동", () => {
    expect(cardMeta(MAP.screens[0]!, "title")).toBe("시작 화면 · 이동 0 · 자동 반영");
    expect(cardMeta(MAP.screens[1]!, "title")).toBe("이동 0 · 도착 여럿 1");
    const html = renderToStaticMarkup(<ScreenPropsView map={MAP} selected="title" />);
    expect(html).toContain("자동 반영 #s1");
    expect(html).toContain('data-part="map-moves"');
    expect(html).toContain("→ 로그인 팝업 · touch_area");
  });

  test("반영 못 한 후보: 확인 전 줄과 속성 탭에 이유", () => {
    const failed = card({
      node: "x:s1/shop",
      key: "shop",
      session: "s1",
      state: "explored",
      title: "상점",
      promotable: true,
      adopt_error: "디스크가 잠겼다",
      adopt_error_kind: "retry",
    });
    const map = { ...MAP, screens: [...MAP.screens, failed] } as ScreenMap;
    expect(cardMeta(failed, null)).toBe("새로 발견 · 이동 0 · 지도 반영 못 함");
    const side = renderToStaticMarkup(<ScreenSidebarView map={map} selected={null} />);
    expect(side).toContain('data-part="map-candidate-error"');
    expect(side).toContain("지도에 반영하지 못했어요 — 디스크가 잠겼다 (지도를 다시 열 때 다시 해요)");
    const props = renderToStaticMarkup(<ScreenPropsView map={map} selected="x:s1/shop" />);
    expect(props).toContain("지도에 반영하지 못했어요 — 디스크가 잠겼다 (지도를 다시 열 때 다시 해요)");
  });

  test("실패 종류별 안내 (검수 1 Mid 2): 내용 문제는 다시 저장·고치기", () => {
    expect(adoptErrorText({ adopt_error: "판정 조건이 없다", adopt_error_kind: "content" })).toBe(
      "지도에 반영하지 못했어요 — 판정 조건이 없다 (화면을 다시 저장하거나 고쳐야 해요)",
    );
    expect(adoptErrorText({ adopt_error: "잠김", adopt_error_kind: "retry" })).toContain("지도를 다시 열 때 다시 해요");
  });
});
