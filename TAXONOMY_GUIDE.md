# Sonagi Unified Taxonomy Guide

이 문서는 Sonagi 생태계의 두 핵심 축인 **Asset Hub (`assets.sonagi.space`, 재료)** 와 **Reference Hub (같은 앱의 두 번째 스키마, 근거)** 의 역할 분리와 태깅 체계를 정의합니다.
과거 하나로 묶여 있던 레거시 데이터는 이 가이드를 기준으로 두 스키마로 분리되었습니다.

> **2026-12 정정.** 별도 서비스 `ref.sonagi.space`(Karakeep)는 폐기했습니다.
> Reference Hub는 독립 앱이 아니라 **Asset Hub 안의 두 번째 스키마**로 구현합니다.
> 스키마·API·권리 모델은 `docs/REFERENCES.md`가 정본입니다.

---

## 1. 아키텍처 역할 분리 (Routing Rules)

| 특성 | Asset Hub / material (`assets.sonagi.space`) | Reference Hub / reference (같은 앱) |
| :--- | :--- | :--- |
| **목적** | 실무에 즉시 가져다 쓸 수 있는 **재사용 가능한 부품** | 기획/디자인 영감을 얻기 위한 **참고용 완성본** |
| **주요 데이터** | 폰트, 아이콘(SVG), 텍스처, 3D 오브젝트, 목업 파일 | 앱/웹 캡처 화면, 포트폴리오 샷, Dribbble/Mobbin 이미지 |
| **허용 확장자** | `ttf`, `otf`, `svg`, `psd`, 투명 배경 `png`/`webp` | `jpg`, `png`, `webp` (주로 캡처된 평면 이미지) |
| **태그 포커스**| 재질(Medium), 확장자(Format), 감성(Style) | 매체(Media), 주제(Tag), 기법(Technique), 시대(Era), 화면 패턴(Pattern) |

---

## 2. 공통 태그 스키마 (Common Prefixes)

두 플랫폼 모두 출처를 명확히 하기 위해 아래 태그를 공통으로 사용합니다.
- `src:the-met`, `src:cma` (공공 박물관 / 오픈소스 API)
- `src:mobbin`, `src:dribbble`, `src:pinterest` (크롤링 소스)
- `src:sonagi-legacy` (사내 기존 Eagle 백업본)

---

## 3. Asset Hub 전용 스키마 (`assets.sonagi.space`)

박물관 큐레이션 및 에셋 스토어 구조를 차용한 "재료" 중심의 분류입니다.

- `category:` (대분류) - `category:typography`, `category:mockups`, `category:3d-object`, `category:ui-component`
- `medium:` / `format:` (매체/포맷) - `medium:watercolor`, `medium:oil`, `format:vector`, `format:transparent`
- `topic:` (주제) - `topic:botanical`, `topic:landscape`, `topic:nature`
- `style:` (아트스타일) - `style:minimal`, `style:retro`, `style:claymorphism`

---

## 4. Reference Hub 스키마 (Asset Hub 내 두 번째 스키마)

참조 데이터는 `works → excerpts → studies → diagrams` 계층을 씁니다.
정본은 `docs/REFERENCES.md`이고, 태그는 material과 섞이지 않도록 `ref:` 접두사를 씁니다.

| 축 | 예 |
| :--- | :--- |
| `ref:media:` (작품 매체) | `ref:media:painting`, `ref:media:web`, `ref:media:course`, `ref:media:video` |
| `ref:tag:` (주제) | `ref:tag:typography`, `ref:tag:contrast` |
| `ref:technique:` (기법) | `ref:technique:kerning`, `ref:technique:layering` |
| `ref:era:` (시대) | `ref:era:baroque`, `ref:era:2020s` |
| `ref:pattern:` (UI 패턴, 화면 한정) | `ref:pattern:hero`, `ref:pattern:checkout` |

권리(`rights`)는 `public-domain` / `internal-only` / `link-only` 세 값을 씁니다.
스키마(`reference_hub.VALID_RIGHTS`)는 `open-source` · `restricted`도 허용하지만,
납품 판정과 UI 배지는 위 세 값만 상정한다. reference는 렌더·납품 파이프라인에서
읽지 않습니다(테이블 분리로 강제).

분류 축과 별도로, 수집 스크립트는 출처·종류를 남기는 메타 태그를 함께 기록합니다.

| 메타 태그 | 쓰는 곳 | 예 |
| :--- | :--- | :--- |
| `ref:source:` | 모든 수집기 | `ref:source:class101`, `ref:source:karakeep`, `ref:source:discord-clip` |
| `ref:kind:` | 명화·교안(구 별칭) | `ref:kind:course`, `ref:kind:painting` — 값은 `ref:media:`와 같다 |
| `ref:collection:` | Karakeep 이관 | `ref:collection:<list-slug>` |

> `ref:kind:`는 `ref:media:`와 같은 값을 담는 구 별칭이다. 새 수집기는 `ref:media:`를
> 쓰고, 기존 `ref:kind:`는 다음 정리 때 `ref:media:`로 흡수한다.

> 구 안(2026-09)의 `platform:` · `pattern:` · `flow:` · `industry:` 평면 태그는 폐기했습니다.
> 화면 캡처만 전제한 스키마라 강의 교안·명화·영상을 담지 못합니다.

---

## 🛠 레거시 마이그레이션 (2026-09 완료)

Eagle 라이브러리 21,500건은 아래 규칙으로 이미 분리되었고, 현재 `asset_hub.db`에는 14,938건이 남아 있습니다.
(`scripts/migrations/migrate_legacy_eagle.py`, `scripts/build_asset_catalog.py`)

1. 기존 `metadata.json`의 폴더명·해상도를 분석해 **화면 캡처본**은 Reference용 스키마로 매핑.
2. 배경이 투명하거나 확장자가 폰트/벡터면 Asset용 스키마로 매핑.
3. 알 수 없는 찌꺼기는 버리거나 `status:needs-review`로 보류.
