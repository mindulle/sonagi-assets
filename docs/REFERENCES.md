# Reference Hub 설계 및 운영 기준 (ASSET-17 ~ ASSET-26)

## 1. 목적과 경계

- Reference Hub는 레퍼런스 작품(`works`), 페이지/화면/프레임 조각(`excerpts`), 해설(`studies`), 도해(`diagrams`)를 관리한다.
- 기존 납품용 자산 테이블 `items`와 **완전히 분리**되며, 렌더(`render_recipe.py`)·export(`export_recipe.py`)·라이선스(`license_policy.py`)·번들(`bundle_delivery.py`) 파이프라인은 Reference 테이블에 접근할 수 없다(`scripts/check_reference_isolation.py`로 CI 강제).

## 2. 인증 결정 (ASSET-16 반영)

- 별도 `ref.sonagi.space` 도메인을 두지 않고, 단일 Asset Hub(`https://assets.sonagi.space`)의 `Materials | References` 탭으로 통합한다.
- 모든 `/api/ref/*` 엔드포인트는 `ASSETS_API_KEY` 기반 인증(`X-Api-Key` 헤더 또는 `/login` HttpOnly 세션 쿠키)이 필수다.
- `<img src="/api/ref/image/...">`는 세션 쿠키 또는 `?token=` 쿼리 토큰으로 보호된다.

## 3. 스키마 요약 (ASSET-17)

- `works`: `id`, `kind`, `title`, `creator`, `year`, `source_platform`, `external_id`, `source_url`, `cover_path`, `rights`, `rights_basis`, `rights_url`, `meta_json`. `(source_platform, external_id)` 부분 유니크 인덱스로 중복 수집을 방지한다.
- `excerpts`: `id`, `work_id`, `kind`, `locator_json`, `title`, `body_text`, `image_path`, `rights` (`NULL`일 때 `COALESCE(excerpts.rights, works.rights)`로 부모 권리 상속).
- `studies`: `id`, `work_id`, `title`, `body_md`, `status`, `wiki_path`, `rights`.
- `study_excerpts`, `diagrams`, `ref_tags`, `ref_doc`, `ref_fts` (FTS5 `tokenize='trigram'`).

## 4. 검색 및 권리 (ASSET-18)

- 3자 이상 질의: `ref_fts MATCH` (trigram) + `ORDER BY rank`.
- 1~2자 질의: `ref_doc` `LIKE` 폴백.
- `internal-only` 권리는 UI/검색에서 `"납품 불가"` 배지를 고정 표시하며, 비공개/격리 필터(`include_internal=False`) 시 제외된다.
