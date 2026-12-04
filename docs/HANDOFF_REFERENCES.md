# Reference Hub 핸드오프 및 실행 순서 (ASSET-26)

## 1. 실행 순서

1. **ASSET-16**: Asset Hub 인증 잠금 (완료 · 브라우저 확인 대기)
2. **ASSET-17**: Reference 스키마 및 멱등 마이그레이션 (`scripts/migrate_reference_schema.py`, `scripts/smoke_reference.py`)
3. **ASSET-18**: FTS5 trigram 검색 계층 및 `/api/ref/search`
4. **ASSET-25**: 납품 격리 가드 (`scripts/check_reference_isolation.py` + CI 게이트) — **ASSET-19 대량 색인 전 필수 통과**
5. **ASSET-19**: Class101 교안 색인 (`scripts/index_class101.py`, 4GB 원본 복사 금지, 480px 썸네일만 `REFERENCES_DIR`에 저장)
6. **ASSET-20**: Reference 탭 UI (`Materials | References`, 모바일 390px 대응)
7. **ASSET-21**: 해설 CRUD (`POST /api/ref/study`) · 화이트리스트 마크다운 · 도해 인라인 렌더
8. **ASSET-22 ~ ASSET-24**: 명화 수집기(`scripts/harvest_paintings.py`), Discord/n8n 클립 연결(`POST /api/ref/ingest`), Karakeep 백업 이관(`scripts/migrate_karakeep.py`)
9. **ASSET-26**: 운영 문서(`DEPLOY.md`, `docs/STATUS.md`, `docs/REFERENCES.md`, `docs/HANDOFF_REFERENCES.md`) 갱신

- **독립 작업**: **ASSET-27** (`items.tags` JSON → `tags`/`item_tags` 정규화)
- **별도 트랙**: **ASSET-29** (에칭 레퍼런스 주제 태깅 — 후보 인벤토리 준비 후 Gemini 라벨링)

## 2. Discord / n8n 클립 연결 안 (ASSET-23)

- 기존 워크플로: `[Bridge] Discord Insight to Wiki (via Reaction)` (`7G1DnfptbQ0j227r`, webhook `discord-web-clip`)
- 호스트 반영 절차 (PR 병합 및 배포 후):
  1. n8n에 `ASSETS_API_KEY` 자격증명(Header Auth: `X-Api-Key`)을 등록한다.
  2. `Summarize_Message` 노드 출력에 `HTTP Request` 노드(`Ingest_To_Reference_Hub`, `continueOnFail: true`)를 병렬 분기로 추가해 `Save_To_Inbox_API` 위키 적재가 실패 영향을 받지 않게 한다.
  3. 대상 URL: `https://assets.sonagi.space/api/ref/ingest` (`message_id`, `title`, `content`, `url`, `author`, `channel_id`, `tags` 전송).
