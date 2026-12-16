"""Run only the tests a change needs.

    python -m tools.run_tests              what your uncommitted changes need
    python -m tools.run_tests --watch      the same, again after every save
    python -m tools.run_tests --list       show the choice, run nothing
    python -m tools.run_tests ui           one group: ui, backend, all, or a feature

A changed module runs the tests that import it, plus its feature's tests below.
Shared or unrecognised code runs everything. CI still runs the whole suite.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
import time
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# feature: (source module names, test file names). Follows the table in AGENTS.md section 7.
FEATURES = {
    "ingestion": (
        "parser ingestion hydra_graph memory_graph cypher_sql entity_resolver ufgs_* xbrl_* derived_metrics registry "
        "sec_acquisition drain_staging background",
        "*ingestion* canonical_load router persistence_restart drain_staging",
    ),
    "schema": ("indexes status memory_graph hydra_graph backup", "canonical_load narrative_search graph_status graph_faults"),
    "provenance": (
        "provenance answer_outcome coverage",
        "provenance* verifier coverage_grading partial_disclosure",
    ),
    "routing": (
        "router question_* query_plan scope company_resolver",
        "router* question_type scope subject_scope company_resolver query_plan",
    ),
    "coldstart": ("coldstart_* stitch tier1_* edgar_submissions", "coldstart_* tier1_*"),
    "retrieval": (
        "retrieval hybrid_retrieval traversal indexes scope",
        "retrieval* hybrid_retrieval multi_hop_traversal neighborhood_* narrative_search",
    ),
    "facts": ("fact_* sec_facts", "fact_* sec_facts*"),
    "security": ("ssrf sec_http http_limits query_ui server", "ssrf http_concurrency"),
}

# Everything depends on these, so a change runs the whole Python suite.
SHARED = (
    "sandbox_engine/buffer.py", "sandbox_engine/graph_store.py", "sandbox_engine/config.py",
    "sandbox_engine/env_settings.py", "tests/conftest.py", "tests/support/*", "tests/fixtures/*",
    "requirements*.txt", "pytest.ini", "*__init__.py",
)

UI_PAGE_TESTS = ("tests/test_studio_css_modules.py", "tests/test_ui_next_server.py",
                 "tests/test_ui_next_auth.py")

NEEDS_NOTHING = ("*.md", "docs/*", ".scratch/*", ".github/*", ".agents/*", ".claude/*",
                 ".gitignore", ".env.example", ".pre-commit-config.yaml", "ruff.toml", "*.sh")


@dataclass
class Plan:
    tests: set = field(default_factory=set)
    all_python: bool = False
    typescript: bool = False  # typecheck and rebuild
    node: bool = False

    def empty(self) -> bool:
        return not (self.tests or self.all_python or self.typescript or self.node)


def all_tests() -> list:
    return sorted(f"tests/{p.name}" for p in (ROOT / "tests").glob("test_*.py"))


def matches(name: str, patterns) -> bool:
    return any(fnmatch(name, p) for p in patterns)


def feature_tests(feature: str) -> set:
    wanted = [f"tests/test_{p}.py" for p in FEATURES[feature][1].split()]
    return {t for t in all_tests() if matches(t, wanted)}


def importers(module: str) -> set:
    """Test files that import `module` (a dotted name) directly."""
    found = set()
    for test in all_tests():
        names = set()
        for node in ast.walk(ast.parse((ROOT / test).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
                names.update(f"{node.module}.{a.name}" for a in node.names)
        if module in names:
            found.add(test)
    return found


def plan_for(paths) -> Plan:
    plan = Plan()
    for path in paths:
        if matches(path, SHARED):
            plan.all_python = True
        elif matches(path, NEEDS_NOTHING):
            continue
        elif path.startswith("tests/test_") and path.endswith(".py"):
            if (ROOT / path).exists():
                plan.tests.add(path)
        elif path.startswith("ui/") and not path.endswith(".py"):
            plan.tests.update(UI_PAGE_TESTS)
            if path.startswith("ui/src/") or path.count("/") == 1:  # ui/build.mjs, package.json
                plan.typescript = plan.node = True
            elif path.endswith((".js", ".mjs")):
                plan.node = True
        elif path.endswith(".py"):
            stem = Path(path).stem
            tests = importers(path[:-3].replace("/", "."))
            for feature, (modules, _) in FEATURES.items():
                if matches(stem, modules.split()):
                    tests |= feature_tests(feature)
            if tests:
                plan.tests |= tests
            else:
                plan.all_python = True
        elif path.startswith("sandbox_engine/data/"):
            plan.tests |= feature_tests("ingestion")
        else:
            plan.all_python = True
    return plan


def plan_for_group(group: str) -> Plan:
    if group == "all":
        return Plan(all_python=True, typescript=True, node=True)
    if group == "ui":
        return Plan(tests=set(UI_PAGE_TESTS), typescript=True, node=True)
    if group == "backend":
        return Plan(tests=set(all_tests()) - set(UI_PAGE_TESTS))
    return Plan(tests=feature_tests(group))


def git(*args) -> list:
    out = subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True)
    return [line for line in out.stdout.split("\0") if line]


def changed_files(staged: bool) -> list:
    if staged:
        return git("diff", "--cached", "--name-only", "--no-renames", "-z")
    return (git("diff", "HEAD", "--name-only", "--no-renames", "-z")
            + git("ls-files", "--others", "--exclude-standard", "-z"))


def commands(plan: Plan) -> list:
    venv = ROOT / ".venv" / "bin" / "python"
    python = str(venv) if venv.exists() else sys.executable
    ui = ROOT / "ui"
    steps = []
    if plan.typescript:
        steps.append((["npm", "run", "typecheck"], ui))
        steps.append((["npm", "run", "build"], ui))
    if plan.node:
        files = sorted(str(p.relative_to(ui)) for p in ui.glob("fingraph/studio/*.test.mjs"))
        steps.append((["node", "--test", *files], ui))
    if plan.all_python:
        steps.append(([python, "-m", "pytest", "tests/", "-q"], ROOT))
    elif plan.tests:
        steps.append(([python, "-m", "pytest", *sorted(plan.tests), "-q"], ROOT))
    return steps


def run(plan: Plan, list_only: bool) -> int:
    if plan.empty():
        print("No tests needed for these changes.")
        return 0
    for command, cwd in commands(plan):
        print(f"\n$ {' '.join(command)}", flush=True)
        if not list_only:
            code = subprocess.run(command, cwd=cwd).returncode
            if code:
                print("\nFAILED")
                return code
    return 0


def snapshot() -> dict:
    files = git("ls-files", "--cached", "--others", "--exclude-standard", "-z")
    return {f: (ROOT / f).stat().st_mtime_ns for f in files if (ROOT / f).is_file()}


def watch() -> int:
    print("Watching for saved changes. Ctrl-C stops.")
    seen = snapshot()
    while True:
        time.sleep(1)
        now = snapshot()
        changed = [f for f in now.keys() | seen.keys() if now.get(f) != seen.get(f)]
        seen = now
        if not changed:
            continue
        print(f"\nChanged: {', '.join(sorted(changed))}")
        run(plan_for(changed), list_only=False)
        # The build rewrites this JavaScript; do not treat that as a new edit.
        seen.update({f: t for f, t in snapshot().items() if fnmatch(f, "ui/fingraph/*.js")})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run only the tests a change needs.")
    parser.add_argument("group", nargs="?", choices=["ui", "backend", "all", *FEATURES])
    parser.add_argument("--staged", action="store_true", help="look at staged changes only")
    parser.add_argument("--list", action="store_true", help="show the commands, run nothing")
    parser.add_argument("--watch", action="store_true", help="run again after every save")
    args = parser.parse_args(argv)
    if args.watch:
        try:
            return watch()
        except KeyboardInterrupt:
            return 0
    plan = plan_for_group(args.group) if args.group else plan_for(changed_files(args.staged))
    return run(plan, args.list)


if __name__ == "__main__":
    sys.exit(main())
