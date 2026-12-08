"""Tests for Step 1: deletion-aware diffs, per-test coverage contexts, static AST graph, and hybrid impact radius."""

from __future__ import annotations

from pathlib import Path

import pytest

from spectract.bundle import Bundle
from spectract.decision import decide
from spectract.impact import build_static_graph, compute_impact_radius, extract_changed_symbols
from spectract.models import ArtifactType, TraceLink
from spectract.pipeline import analyze
from spectract.runner import make_workspace, remove_workspace, run_pytest

DATASET = Path(__file__).resolve().parents[2] / "dataset" / "generated"


def _mini_bundle(repo_files: dict[str, str], base_files: dict[str, str] | None = None,
                 regression_files: dict[str, str] | None = None, texts: dict[str, str] | None = None,
                 meta: dict | None = None) -> Bundle:
    default_texts = {"requirements": "", "spec": "", "plan": "", "tasks": "", "mr": ""}
    if texts:
        default_texts.update(texts)
    return Bundle(
        root=Path("/tmp/mini"),
        meta=meta or {"id": "mini", "title": "mini", "src_dir": "src", "tests_dir": "tests"},
        texts=default_texts,
        repo_files=repo_files,
        base_files=base_files,
        regression_files=regression_files or {},
        requirements=[],
    )


def test_file_diff_preserves_deletions_and_anchors():
    b = _mini_bundle(
        base_files={"src/a.py": "def f(x):\n    y = x + 1\n    z = y * 2\n    return z\n"},
        repo_files={"src/a.py": "def f(x):\n    return x\n"},
    )
    diff = b.file_diff("src/a.py")
    assert diff.status == "modified"
    assert diff.removed_lines == {2, 3, 4}
    assert diff.added_lines == {2}

    b_del = _mini_bundle(
        base_files={"src/a.py": "def f(x):\n    y = x + 1\n    return x\n"},
        repo_files={"src/a.py": "def f(x):\n    return x\n"},
    )
    d2 = b_del.file_diff("src/a.py")
    assert d2.added_lines == set()
    assert d2.removed_lines == {2}
    assert d2.anchor_lines  # anchored onto surviving function lines


def test_per_test_coverage_records_parametrized_and_fixture_contexts():
    files = {
        "src/calc.py": (
            "def setup_factor():\n"
            "    return 2\n\n"
            "def add(a, b):\n"
            "    return a + b\n\n"
            "def mul(a, b):\n"
            "    return a * b\n"
        ),
        "tests/test_calc.py": (
            "import pytest\n"
            "from calc import add, mul, setup_factor\n\n"
            "@pytest.fixture\n"
            "def factor():\n"
            "    return setup_factor()\n\n"
            "@pytest.mark.parametrize('x,y,exp', [(1, 2, 3), (4, 5, 9)])\n"
            "def test_add(x, y, exp):\n"
            "    assert add(x, y) == exp\n\n"
            "def test_mul(factor):\n"
            "    assert mul(3, factor) == 6\n"
        ),
    }
    work = make_workspace(files)
    try:
        run = run_pytest(work, ["tests"], src_dir="src", with_coverage=True, per_test_coverage=True)
    finally:
        remove_workspace(work)

    assert run.all_passed
    ctx = run.line_contexts.get("src/calc.py", {})
    # Line 2 (setup_factor) executed in test_mul fixture setup
    assert any("test_mul|setup" in c for c in ctx.get(2, []))
    # Line 5 (add) executed in both parametrized cases of test_add
    add_ctxs = ctx.get(5, [])
    assert any("test_add[1-2-3]|run" in c for c in add_ctxs)
    assert any("test_add[4-5-9]|run" in c for c in add_ctxs)
    assert not any("test_mul" in c for c in add_ctxs)
    # Line 8 (mul) executed only in test_mul
    mul_ctxs = ctx.get(8, [])
    assert any("test_mul|run" in c for c in mul_ctxs)
    assert not any("test_add" in c for c in mul_ctxs)


def test_static_graph_handles_constants_deleted_symbols_and_configs():
    b = _mini_bundle(
        base_files={
            "src/pkg/core.py": "RATE = 10\ndef old_helper():\n    return RATE\ndef compute(x):\n    return x * RATE\n",
            "src/pkg/caller.py": "from pkg.core import compute, old_helper\ndef run(x):\n    return compute(x) + old_helper()\n",
            "config/rules.yaml": "rate: 10\n",
            "tests/test_run.py": "from pkg.caller import run\ndef test_run():\n    assert run(1) == 20\n",
        },
        repo_files={
            "src/pkg/core.py": "RATE = 15\ndef compute(x):\n    return x * RATE\n",
            "src/pkg/caller.py": (
                "from pkg.core import compute, old_helper\n"
                "CFG = 'config/rules.yaml'\n"
                "def run(x):\n"
                "    return compute(x) + old_helper()\n"
            ),
            "config/rules.yaml": "rate: 15\n",
            "tests/test_run.py": "from pkg.caller import run\ndef test_run():\n    assert run(1) == 20\n",
        },
        texts={"plan": "Only `compute` is changed. `RATE` is unchanged."},
    )
    graph = build_static_graph(b)
    assert "src/pkg/caller.py" in graph.module_importers.get("src/pkg/core.py", set())
    assert ("src/pkg/caller.py", "CFG") in graph.config_consumers.get("config/rules.yaml", set())

    impact = compute_impact_radius(b, trace=[])
    assert impact.mode == "static"
    reasons = {(u.symbol, u.reason) for u in impact.undeclared_impacts}
    assert ("old_helper", "deleted_symbol_still_referenced") in reasons
    assert ("<config>", "changed_config_with_consumers") in reasons
    assert ("RATE", "untraced_symbol_hits_existing_tests") in reasons
    # Negated mention in plan.md must NOT mark RATE as declared
    rate_sym = next(s for s in impact.changed_symbols if s.symbol == "RATE")
    assert rate_sym.declared is False


def test_negated_plan_mention_is_not_treated_as_declared():
    b = _mini_bundle(
        base_files={"src/p.py": "def shipping(x):\n    return 5\n\ndef total(x):\n    return x + shipping(x)\n"},
        repo_files={"src/p.py": "def shipping(x):\n    return 0\n\ndef total(x):\n    return x + shipping(x) - 1\n"},
        texts={"plan": "Update `total` to subtract discount. `shipping` is unchanged.", "tasks": "Edit `src/p.py`."},
    )
    trace = [TraceLink(requirement_id="FR-4", artifact=ArtifactType.CODE, location="src/p.py:4:total", method="explicit")]
    syms, _, _ = extract_changed_symbols(b, trace)
    by_name = {s.symbol: s for s in syms}
    assert by_name["total"].declared is True
    assert by_name["shipping"].declared is False


@pytest.mark.skipif(not DATASET.exists(), reason="run dataset/build_dataset.py first")
def test_dataset_hybrid_impact_clean_vs_regression_vs_scope_creep():
    # 1. Clean bundle: hybrid impact runs, 0 undeclared impacts, all artifacts TRUST in lean.
    clean = analyze(DATASET / "T1-loyalty-discount__correct", llm_provider="none", use_cache=False)
    assert clean.impact is not None
    assert clean.impact.mode == "hybrid"
    assert clean.impact.undeclared_impacts == []
    assert clean.impact.recommended_tests  # tells reviewer which tests to run
    assert "R-4" in clean.impact.declared_earlier_requirements
    assert {v.decision for v in decide(clean, "lean").verdicts} == {"TRUST"}

    # 2. Regression bundle: shipping() is undeclared and hits R-3 dynamically.
    reg = analyze(DATASET / "T1-loyalty-discount__regression", llm_provider="none", use_cache=False)
    assert reg.impact is not None
    assert any(
        u.symbol == "shipping" and "R-3" in u.impacted_requirements
        for u in reg.impact.undeclared_impacts
    )
    assert any(f.check == "undeclared_impact" and "R-3" in f.requirement_ids for f in reg.findings)

    # 3. Scope creep bundle: Order model edit in out-of-scope models.py hits earlier requirements.
    creep = analyze(DATASET / "T1-loyalty-discount__scope_creep", llm_provider="none", use_cache=False)
    assert creep.impact is not None
    assert any(
        u.path == "src/shopcore/models.py" and u.symbol == "Order" and u.impacted_requirements
        for u in creep.impact.undeclared_impacts
    )
    assert decide(creep, "lean").verdicts
    code_v = next(v for v in decide(creep, "lean").verdicts if v.artifact == ArtifactType.CODE)
    assert code_v.decision == "JUDGE"
