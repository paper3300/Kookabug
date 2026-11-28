# 에이전트 안내

예제 게임 SampleRPG의 Kookabug 워크스페이스다. 아래 표시 밖은 사람이 자유롭게 고친다.

<!-- kookabug:begin -->
## Kookabug 워크스페이스 규칙 (자동 관리 구간 — 이 표시 사이는 Kookabug가 다시 쓴다)

- 폴더: `tests/` 테스트 그래프, `subgraphs/` 서브그래프, `targets/` 찾기 대상(`*.target.json` +
  PNG), `screens/` 화면 지도, `runs/` 실행 기록(읽기 전용), `.kookabug/` 개인 설정·캐시(Git 제외)
- 파일 형식은 Kookabug 저장소의 `Docs/Design/그래프 JSON 스키마 v0.md`·`워크스페이스 구조.md`
- 그래프는 Kookabug MCP 도구(`kb_graph_create`·`kb_graph_patch`)로 고친다. 노드 ID를 바꾸지 않는다
- 도구는 `kb_toolset_enable`로 툴셋(graph_edit·run·observe·control·screens)을 켠 뒤 쓴다
- 실패 분석은 `kb_run_status`(실패 요약)·`kb_run_events`부터 본다. 그다음 `kb_run_artifact_get`
  (스크린샷)·`kb_run_compare`(지난 성공과 비교)
- 비밀값(비밀번호·토큰)을 파일·그래프에 쓰지 않는다. 그래프에서는 `{"$secret": "키"}`로 가리킨다
- 플러그인 설치·제거·준비와 개발 모듈(`--plugin-module`) 실행은 사람만 한다 (에이전트 도구 없음)
- 작업을 시작하면 `kb_knowledge_search`로 관련 지식·위키(`wiki/`)를 먼저 찾는다(`kb_project_info`의
  위키 목록도 본다). 치트·조작 방법을 새로 알아내면 위키에 쓰고, 치트는 지식 항목(치트)으로도
  더한다(채택은 사람)
- 실행을 시작했으면 할 다른 일이 없을 때 `kb_run_status` `wait_ms=600000` 한 번으로 기다린다
  (끝나거나 주의 사건이면 돌아온다). `kb_run_events` 폴링·`kb_screen_capture`로 진행을 지켜보지
  않는다(실패 분석 때만). 테스트를 준비 단계로 쓰고 이어서 조작하면 `kb_run_start`
  `keep_game: true` — 다시 띄우고 재로그인하면 게임 서버에 남은 세션 때문에 다른 화면이 나올 수
  있다. `keep_game` 없이 돌린 실행의 게임은 끝나면 꺼진다(그때만 `kb_app_launch`로 다시 띄운다)
- 게임 조작은 대화 작업에서도 `kb_explore_step`으로 한다(탐색 세션이 없으면 자동 기록 세션이 열려
  화면 지도에 남는다). 처음 보는 화면(`new_screen`·`unknown_screen`)은 `kb_screen_save`로 저장한다 —
  지도에 바로 반영된다. 되돌릴 수 없는 동작은 누르지 말고 `untried`로 남긴다. 비밀값 칸은 클릭한 뒤
  입력한다. 글자 입력이 화면에 안 나타나면(게임 콘솔 등) `method: keys`
- 같은 게임 실행 파일의 다른 프로세스 경고(`foreign_game_pids`·`foreign_game_process`)는 다른 작업·
  사람이 띄운 바깥 원인일 수 있다 — 끄지 않고 보고에 적는다
- 지식(`knowledge/`)은 `kb_knowledge_apply` 연산(add·revise·supersede·mark_conflicted·
  attach_evidence·set_status)으로만 바꾼다. 근거는 원본·증거 묶음·실행이다(위키·주장은 근거가
  아니다). 사람 근거·치트 채택·미지수 답은 사람만 쓴다. 산문은 `kb_wiki_write`(`wiki/`)로 쓴다
- 실패는 `kb_case_open`으로 사건을 열고 가설·필요한 정보를 남긴다. 사건을 닫는 것은 채택·사람뿐이다.
  수리는 `kb_adopt_request`로 요청한다(검증 실행은 Kookabug가 고른다)
- 플레이북 판 `kookabug.playbooks/0`
<!-- kookabug:end -->
