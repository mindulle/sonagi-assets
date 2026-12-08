#!/usr/bin/env python3
r"""산출물 계약 헤더 — "이 SVG는 어느 값·구조·룰로 만들어졌나"를 네 칸에 고정한다.

골든 기준선은 SVG 바이트가 같은지만 본다. 그래서 토큰을 고치거나 판정 룰셋을
바꿔도 산출물은 조용히 지나간다. 계약 헤더는 그 조용한 변화를 이름으로 남긴다.

| 칸               | 값                                   | 왜                    |
| ---------------- | ------------------------------------ | --------------------- |
| `schema_version` | 계약 헤더 자신의 판(현재 1)          | 헤더 형식 개정 추적   |
| `tokens_version` | `tokens/semantic.json` sha256 앞 12  | 팔레트 개정 추적      |
| `style_id`       | `<이름>@<해석된 스타일 해시 12>`     | 축 조합 동일성 판정   |
| `ruleset_version`| `rules/ruleset.json`의 version      | 어떤 룰로 판정했나    |

`style_id`는 파일 해시가 아니라 **해석된 스타일**(축 병합 후)의 해시다.
같은 축 조합이면 파일이 달라도 같은 id가 나오고, 축 값이 1px이라도 다르면
다른 id가 나온다. 스타일 이름만 보고 "같은 스킨"이라 착각하는 일을 막는다.

## 표면 계약(surface contract) — 선택 칸 두 개

핵심 4칸은 그대로 두고, 산출물이 **어느 표면을 향하는지**를 선언하는 칸을
선택으로 얹는다. 선언하지 않으면 지금까지처럼 `internal`로 본다(하위 호환).

| 칸              | 값                                    | 뜻                                   |
| --------------- | ------------------------------------- | ------------------------------------ |
| `surface_scope` | `internal` \| `client-bespoke`        | 사내 생태계용 / 고객 맞춤(외부 제출) |
| `svg_scope`     | `diagrams_and_icons_only`             | SVG는 도해·아이콘만                  |

`surface_scope == "client-bespoke"`이면 하우스 흔적이 외부 산출물로 새면 안 된다.

- `--mds-*` 토큰(민들레 하우스 디자인 시스템) — 내부 표면 전용
- 내부 티켓 ID(`MDS-123`, `GRAPH-143`)
- 개인 연락처·외부 링크·QR(`CONTEST_PLAYBOOK` §1·§5)

`svg_scope == "diagrams_and_icons_only"`이면 코드/LLM이 그린 큰 장식·삽화 SVG를
사진 슬롯에 넣을 수 없다. 작은 UI 아이콘(<= 64px)과 라벨이 붙은 구조 도해
(<= 8개 노드)만 허용한다. 판정은 `lint_render.py`가 하고, 여기서는 **무엇이
위반인지**를 한 곳에서 정의한다.

사용::

    from contract import stamp
    manifest["contract"] = stamp(style, tokens_path=args.tokens,
                                 surface_scope=recipe.get("surface_scope"))
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULESET = ROOT / "rules" / "ruleset.json"

CONTRACT_SCHEMA_VERSION = 1
FIELDS = ("schema_version", "tokens_version", "style_id", "ruleset_version")

SURFACE_INTERNAL = "internal"
SURFACE_CLIENT_BESPOKE = "client-bespoke"
SURFACE_SCOPES = (SURFACE_INTERNAL, SURFACE_CLIENT_BESPOKE)

SVG_DIAGRAMS_AND_ICONS = "diagrams_and_icons_only"
SVG_SCOPES = (SVG_DIAGRAMS_AND_ICONS,)

# 선택 칸 — 선언했을 때만 매니페스트·판정에 참여한다.
SCOPE_FIELDS = ("surface_scope", "svg_scope")
# 레시피 `contract` 블록이 받는 키 = 핵심 4칸 + 선택 2칸
RECIPE_FIELDS = FIELDS + SCOPE_FIELDS

# --- client-bespoke 누출 탐지 패턴 -----------------------------------------
# 하우스 토큰: CSS 변수 이름. `--mds-`는 민들레 디자인 시스템 표식이다.
HOUSE_TOKEN_RE = re.compile(r"--mds-[A-Za-z0-9-]+")
# 내부 티켓 ID: MDS-123 / GRAPH-143. 대소문자 혼용도 잡는다.
INTERNAL_ID_RE = re.compile(r"\b(?:MDS|GRAPH|ASSET|CEO|WORK)-\d+\b", re.IGNORECASE)
# 이메일
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# 외부 URL(프로토콜 명시). 내부 도메인은 별도로 잡는다.
URL_RE = re.compile(r"\b(?:https?|ftp)://[^\s\"'<>)]+", re.IGNORECASE)
# 내부 도메인 — 공개 엔트리에서 우리 인프라를 가리키면 안 된다.
INTERNAL_DOMAIN_RE = re.compile(r"\b(?:[a-z0-9-]+\.)*sonagi\.space\b", re.IGNORECASE)
# 전화번호(한국·국제 혼용). 하이픈/공백으로 끊긴 형태만 잡아 연도·수치 오탐을 줄인다.
PHONE_RE = re.compile(r"(?<![\d-])(?:\+?\d{1,3}[- ]?)?(?:0\d{1,2})[- ]\d{3,4}[- ]\d{4}(?![\d-])")
# QR 표식 — 이미지 자체는 디코드하지 않고, 라벨·주석에 남은 표식만 본다.
QR_RE = re.compile(r"(?i)\bqr[-_ ]?code\b|\bqr\b")
# SNS/메신저 핸들 — 플레이북이 금지하는 개인 채널.
SNS_RE = re.compile(
    r"(?i)\b(?:instagram|insta|twitter|x\.com|tiktok|facebook|fb\.com|linkedin|"
    r"kakao(?:talk)?|telegram|discord|whatsapp|threads)\b"
)

# base64/data URI는 알파벳에 `-`·`@`·`:`·`.`이 없어 위 패턴과 겹치지 않는다.
# 그래도 긴 임베드를 먼저 걷어내 스캔 비용과 오탐을 함께 줄인다.
EMBED_RE = re.compile(r"data:[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+")
TAG_RE = re.compile(r"<[^>]+>")


def sha12(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()[:12]


def canonical(value) -> str:
    """dict/list를 키 정렬 JSON으로 — 같은 내용이면 같은 문자열."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def tokens_version(path: str | Path) -> str:
    return sha12(Path(path).read_bytes())


def style_id(style: dict) -> str:
    name = style.get("name") or "default"
    return f"{name}@{sha12(canonical(style))}"


def ruleset_version(path: str | Path = RULESET) -> str:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"룰셋이 없습니다: {path}")
    return json.loads(path.read_text())["version"]


def validate_surface_scope(value, name="surface_scope") -> str:
    if value not in SURFACE_SCOPES:
        raise ValueError(f"{name}: {value!r}은(는) {'/'.join(SURFACE_SCOPES)} 중 하나여야 합니다")
    return value


def validate_svg_scope(value, name="svg_scope") -> str:
    if value not in SVG_SCOPES:
        raise ValueError(f"{name}: {value!r}은(는) {'/'.join(SVG_SCOPES)} 중 하나여야 합니다")
    return value


def stamp(
    style: dict,
    tokens_path: str | Path,
    surface_scope: str | None = None,
    svg_scope: str | None = None,
) -> dict:
    """계약 헤더를 만든다. 표면 칸은 **선언했을 때만** 넣는다(하위 호환)."""
    header = {
        "schema_version": CONTRACT_SCHEMA_VERSION,
        "tokens_version": tokens_version(tokens_path),
        "style_id": style_id(style),
        "ruleset_version": ruleset_version(),
    }
    if surface_scope is not None:
        header["surface_scope"] = validate_surface_scope(surface_scope)
    if svg_scope is not None:
        header["svg_scope"] = validate_svg_scope(svg_scope)
    return header


def validate(value, name="contract") -> None:
    """레시피가 선언한 계약 헤더를 검사한다. 값은 렌더 시점에 다시 계산한다."""
    if value is None:
        return
    if not isinstance(value, dict):
        raise ValueError(f"{name}: 객체여야 합니다")
    unknown = set(value) - set(RECIPE_FIELDS)
    if unknown:
        raise ValueError(f"{name}: 알 수 없는 키 {sorted(unknown)}")
    version = value.get("schema_version")
    if version is not None and version != CONTRACT_SCHEMA_VERSION:
        raise ValueError(f"{name}: schema_version {version}은 이 렌더러({CONTRACT_SCHEMA_VERSION})와 다릅니다")
    if value.get("surface_scope") is not None:
        validate_surface_scope(value["surface_scope"], f"{name}.surface_scope")
    if value.get("svg_scope") is not None:
        validate_svg_scope(value["svg_scope"], f"{name}.svg_scope")


def scope_fields(source: dict | None) -> dict:
    """레시피(또는 매니페스트 계약)에서 표면 칸만 뽑는다.

    레시피 최상위 키와 `contract` 블록을 모두 받는다. `contract` 블록이 이긴다.
    """
    source = source or {}
    block = source.get("contract") if isinstance(source.get("contract"), dict) else {}
    out = {}
    for key in SCOPE_FIELDS:
        value = block.get(key, source.get(key))
        if value is not None:
            out[key] = value
    return out


def scrub_embeds(text: str) -> str:
    """data URI·base64 임베드를 걷어낸다 — 스캔 대상은 사람이 읽는 표면뿐이다."""
    return EMBED_RE.sub("", text or "")


def visible_text(svg_text: str) -> str:
    """SVG에서 사람이 읽는 표면만 남긴다.

    태그 이름·속성 값(`href`, `style`)까지 다 보면 base64·내부 id 오탐이 난다.
    텍스트 노드 + `aria-label`/`<title>`/`<desc>` 값만 본다.
    """
    text = scrub_embeds(svg_text or "")
    chunks = []
    for tag in re.findall(r"<[^>]+>", text):
        for attr in ("aria-label", "title", "desc"):
            match = re.search(rf'{attr}="([^"]*)"', tag)
            if match:
                chunks.append(match.group(1))
    chunks.extend(TAG_RE.sub(" ", text).split())
    return "\n".join(chunks)


def leak_findings(text: str) -> list[dict]:
    """client-bespoke 표면에 새면 안 되는 흔적을 찾는다.

    반환: `[{"kind": ..., "match": ...}]`. 결정론적이며 네트워크를 쓰지 않는다.
    QR은 이미지를 디코드하지 않는다 — 라벨/주석에 남은 표식만 본다(플레이북 §5).

    두 층으로 나눠 본다.

    - **구조 흔적**(`house_token`·`internal_id`): `<style>`·`style=`·id에도 남으므로
      임베드만 걷어낸 전체 텍스트에서 찾는다. base64는 알파벳에 `-`가 없어
      `--mds-`와 겹치지 않고, `MDS-123` 같은 하이픈 형태도 우연히 나오지 않는다.
    - **표면 흔적**(연락처·URL·QR·SNS): 사람이 읽는 텍스트·`aria-label`만 본다.
    """
    full = scrub_embeds(text)
    surface = visible_text(text)
    checks = (
        ("house_token", HOUSE_TOKEN_RE, full),
        ("internal_id", INTERNAL_ID_RE, full),
        ("email", EMAIL_RE, surface),
        ("url", URL_RE, surface),
        ("internal_domain", INTERNAL_DOMAIN_RE, surface),
        ("phone", PHONE_RE, surface),
        ("qr", QR_RE, surface),
        ("sns", SNS_RE, surface),
    )
    found, seen = [], set()
    for kind, pattern, haystack in checks:
        for match in pattern.findall(haystack):
            value = match if isinstance(match, str) else (match[0] if match else "")
            key = (kind, value.lower())
            if not value or key in seen:
                continue
            seen.add(key)
            found.append({"kind": kind, "match": value})
    return found


def describe_leaks(findings: list[dict], limit: int = 5) -> str:
    return "; ".join(f"{f['kind']}:{f['match']}" for f in findings[:limit])


# --- svg_scope 판정 임계값 ---------------------------------------------------
# 한 곳에서 정의하고 `rules/ruleset.json`이 같은 값을 참조한다. 숫자를 두 곳에
# 적으면 조용히 갈라지므로, 룰 파일은 설명만 갖고 값은 여기서 읽어도 된다.
ICON_MAX_PX = 64
DIAGRAM_MAX_NODES = 8
LARGE_SVG_WIDTH = 240
LARGE_SVG_HEIGHT = 180
LARGE_SVG_SHAPES = 12

# 도해의 결로 보는 shape 태그(사각·원·선·경로…). `<text>`·`<image>`는 세지 않는다.
SHAPE_TAGS = ("rect", "circle", "ellipse", "line", "polyline", "polygon", "path")


def _num(value, default=0.0):
    match = re.search(r"-?\d+(?:\.\d+)?", value or "")
    return float(match.group(0)) if match else default


def svg_root_size(root) -> tuple[float, float]:
    """<svg> 루트의 (width, height). viewBox만 있으면 viewBox 크기로 근사한다."""

    def local(tag):
        return tag.split("}")[-1]

    width, height = _num(root.get("width")), _num(root.get("height"))
    if (width <= 0 or height <= 0) and root.get("viewBox"):
        parts = re.findall(r"-?\d+(?:\.\d+)?", root.get("viewBox"))
        if len(parts) == 4:
            width = width or float(parts[2])
            height = height or float(parts[3])
    return width, height


def svg_shape_count(root) -> int:
    def local(tag):
        return tag.split("}")[-1]

    return sum(1 for el in root.iter() if local(el.tag) in SHAPE_TAGS)


def svg_has_text(root) -> bool:
    def local(tag):
        return tag.split("}")[-1]

    return any(local(el.tag) == "text" and "".join(el.itertext()).strip() for el in root.iter())


def svg_scope_verdict(width: float, height: float, shapes: int, has_text: bool) -> tuple[str, str]:
    """`diagrams_and_icons_only` 판정.

    반환: `(kind, reason)` where kind in `{"icon", "diagram", "blocker", "graphic"}`.

    - **icon**: `max(width, height) <= 64` — 크기만 보면 UI 글리프다.
    - **diagram**: 라벨(`<text>`)이 있고 프리미티브가 `<= 8`인 구조 도해. 도해는
      캔버스만큼 클 수 있으므로 크기를 따지지 않는다. 노드/화살표 = 프리미티브로 근사.
    - **blocker**: 큰 SVG(가로 >= 240 또는 세로 >= 180)이면서 **프리미티브가 12개를
      넘고 라벨이 없는** 장식·삽화. 사진을 대신한 벡터.
    - **graphic**: 그 밖의 작은 그래픽(65~239px)은 모티프·불릿일 수 있어 통과시킨다.
    """
    longest = max(width, height)
    if 0 < longest <= ICON_MAX_PX:
        return "icon", f"{width:.0f}×{height:.0f} 아이콘"
    if has_text and shapes <= DIAGRAM_MAX_NODES:
        return "diagram", f"라벨 도해 {shapes}개 프리미티브"
    large = width >= LARGE_SVG_WIDTH or height >= LARGE_SVG_HEIGHT
    if large and not has_text and shapes > LARGE_SVG_SHAPES:
        return (
            "blocker",
            f"{width:.0f}×{height:.0f} 장식 SVG — 라벨 없음, 프리미티브 {shapes}개"
            f"(큰 삽화 허용 {LARGE_SVG_SHAPES}개, 도해 허용 {DIAGRAM_MAX_NODES}개)",
        )
    return "graphic", f"{width:.0f}×{height:.0f} 그래픽 — 아이콘/도해 아님"


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="현재 값으로 계약 헤더를 출력한다")
    ap.add_argument("--tokens", default=str(ROOT / "tokens/semantic.json"))
    ap.add_argument("--style", default=None, help="styles/*.json — 없으면 default")
    ap.add_argument("--surface-scope", choices=SURFACE_SCOPES, default=None)
    ap.add_argument("--svg-scope", choices=SVG_SCOPES, default=None)
    args = ap.parse_args()

    sys_path = str(ROOT / "scripts")
    import sys

    if sys_path not in sys.path:
        sys.path.insert(0, sys_path)
    from render_recipe import DEFAULT_STYLE, deep_merge
    from style_axes import load_style

    style = DEFAULT_STYLE
    if args.style:
        style = deep_merge(DEFAULT_STYLE, load_style(args.style))
    print(
        json.dumps(
            stamp(style, args.tokens, surface_scope=args.surface_scope, svg_scope=args.svg_scope),
            indent=4,
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
