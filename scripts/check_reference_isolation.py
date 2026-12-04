"""Reference Hub delivery isolation guard (ASSET-25).

Verifies that delivery/render/export scripts never reference Reference Hub tables,
modules, or storage paths so internal-only references can never leak into outputs.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_TARGETS = (
    "scripts/render_recipe.py",
    "scripts/export_recipe.py",
    "scripts/license_policy.py",
    "scripts/bundle_delivery.py",
)

FORBIDDEN_IDENTIFIERS = (
    "reference_hub",
    "REFERENCES_DIR",
    "study_excerpts",
    "ref_fts",
    "ref_doc",
    "ref_tags",
)

FORBIDDEN_SQL_TABLES = ("works", "excerpts", "studies", "diagrams")
_SQL_TABLE_RE = re.compile(
    r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+(?:\"|\'|`)?(?:"
    + "|".join(FORBIDDEN_SQL_TABLES)
    + r")(?:\"|\'|`)?\b",
    re.IGNORECASE,
)
_IDENT_RE = re.compile(r"\b(?:" + "|".join(re.escape(x) for x in FORBIDDEN_IDENTIFIERS) + r")\b")


def scan_text(text: str, filename: str = "<string>") -> list[str]:
    violations: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for m in _IDENT_RE.finditer(line):
            violations.append(f"{filename}:{lineno}: forbidden reference identifier '{m.group(0)}'")
        for m in _SQL_TABLE_RE.finditer(line):
            violations.append(f"{filename}:{lineno}: forbidden reference table SQL '{m.group(0)}'")
    return violations


def check_files(paths: list[Path]) -> list[str]:
    violations: list[str] = []
    for path in paths:
        if not path.is_file():
            violations.append(f"{path}: target file not found")
            continue
        violations.extend(scan_text(path.read_text(encoding="utf-8"), str(path)))
    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Check Reference Hub isolation in delivery pipeline.")
    parser.add_argument("files", nargs="*", help="Files to scan (defaults to delivery/render scripts)")
    args = parser.parse_args()

    targets = [Path(f) for f in args.files] if args.files else [ROOT / rel for rel in DEFAULT_TARGETS]
    violations = check_files(targets)
    if violations:
        for v in violations:
            print(f"ISOLATION VIOLATION: {v}", file=sys.stderr)
        return 1
    print(f"OK: Reference isolation verified across {len(targets)} files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
