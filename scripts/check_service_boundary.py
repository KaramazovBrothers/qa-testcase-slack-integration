"""Import boundary between the case generator and the report service.

Two services share this repository but not their code. A cross-import would
make one service silently depend on the other's schema, events and helpers, and
the "merge both branches into one later" step would then break at runtime.
The rule is checked here so it fails in the gate, not in production:

- `app/report/**` must not import generator modules;
- generator modules must not import `app.report`;
- `static-src/report/**` must not import `static-src/generator/**`;
- `static-src/generator/**` must not import `static-src/report/**`.

Shared, read-only infrastructure is allowed in both directions:
`app.storage`, `app.current_user`, `app.local_access`, `app.config`.
`app.main` is the single composition point and may mount both.

Usage: python3 scripts/check_service_boundary.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REPORT_DIRS = {ROOT / "app" / "report"}
GENERATOR_DIRS = {
    ROOT / "app",
}
GENERATOR_EXCLUDE = {
    ROOT / "app" / "report",
    # `storage.initialize()` is the composition point: it applies the report
    # migrations exactly like `app.main` mounts the report router.
    ROOT / "app" / "storage.py",
}
REPORT_JS_DIRS = {ROOT / "static-src" / "report"}
GENERATOR_JS_DIRS = {ROOT / "static-src" / "generator"}

# Modules the report service may not reach into: generator-specific code.
GENERATOR_MODULES = {
    "app.slack_events",
    "app.slack_history",
    "app.slack_stream",
    "app.slack_client",
    "app.slack_threads",
    "app.slack_routes",
    "app.slack_people",
    "app.local_api",
    "app.workspace_api",
    "app.webview_api",
    "app.webview_apk",
    "app.webview",
    "app.case_images",
    "app.case_images_api",
    "app.mentions",
    "app.slack_oauth",
}

# Modules both services may import: storage, identity, access mode, config.
SHARED_MODULES = {
    "app",
    "app.storage",
    "app.current_user",
    "app.local_access",
    "app.db_adapter",
    "app.pg_schema",
}

PY_IMPORT_RE = re.compile(r"(?m)^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))")
JS_IMPORT_RE = re.compile(r"""(?m)^\s*(?:import[\s\S]*?from\s*|export[\s\S]*?from\s*|import\s*)['"]([^'"]+)['"]""")


def module_of(spec: str) -> str:
    parts = spec.split(".")
    while parts and not parts[-1].isupper():
        candidate = ".".join(parts)
        if parts[-1] in {"storage", "current_user", "local_access", "db_adapter", "pg_schema"}:
            return candidate
        parts.pop()
        if len(parts) <= 1:
            break
    return ".".join(parts)


def under(path: Path, roots: set[Path]) -> bool:
    return any(root == path or root in path.parents for root in roots)


def python_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def check_report_imports_report_only(path: Path, problems: list[str]) -> None:
    text = path.read_text(encoding="utf-8")
    for match in PY_IMPORT_RE.finditer(text):
        spec = match.group(1) or match.group(2)
        module = spec if not spec.endswith(" import") else spec
        if module.startswith("app.report"):
            continue
        top = module.split(".")[0]
        if top != "app":
            continue
        if module in SHARED_MODULES:
            continue
        if module in GENERATOR_MODULES:
            problems.append(f"{path.relative_to(ROOT)}: report imports generator module `{module}`")
            continue
        if module.startswith("app."):
            name = ".".join(module.split(".")[:2])
            if name in GENERATOR_MODULES:
                problems.append(f"{path.relative_to(ROOT)}: report imports generator module `{name}`")
            elif name not in SHARED_MODULES:
                problems.append(
                    f"{path.relative_to(ROOT)}: report imports `{module}`, which is neither "
                    f"shared nor declared in this script"
                )


def check_generator_imports(path: Path, problems: list[str]) -> None:
    text = path.read_text(encoding="utf-8")
    for match in PY_IMPORT_RE.finditer(text):
        spec = match.group(1) or match.group(2)
        if spec == "app.report" or spec.startswith("app.report."):
            problems.append(f"{path.relative_to(ROOT)}: generator imports the report service `{spec}`")


def check_js(problems: list[str]) -> None:
    for report_root in REPORT_JS_DIRS:
        for path in sorted(report_root.rglob("*.js")):
            for spec in JS_IMPORT_RE.findall(path.read_text(encoding="utf-8")):
                if "/generator/" in spec or spec.startswith("../generator"):
                    problems.append(f"{path.relative_to(ROOT)}: report UI imports generator UI `{spec}`")
    for generator_root in GENERATOR_JS_DIRS:
        for path in sorted(generator_root.rglob("*.js")):
            for spec in JS_IMPORT_RE.findall(path.read_text(encoding="utf-8")):
                if "/report/" in spec or spec.startswith("../report"):
                    problems.append(f"{path.relative_to(ROOT)}: generator UI imports report UI `{spec}`")


def main() -> int:
    problems: list[str] = []
    for root in REPORT_DIRS:
        for path in python_files(root):
            check_report_imports_report_only(path, problems)
    for root in GENERATOR_DIRS:
        for path in python_files(root):
            if under(path, GENERATOR_EXCLUDE):
                continue
            check_generator_imports(path, problems)
    check_js(problems)

    if problems:
        print("Service boundary violated:\n")
        for problem in problems:
            print("  " + problem)
        return 1
    print("Service boundary OK: report and generator import nothing from each other.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
