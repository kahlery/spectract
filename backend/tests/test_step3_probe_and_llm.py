"""Tests for Step 3: OpenAI (gpt-6-luna Responses API), vLLM client, token/cost tracking,
sandboxed probe execution, and the bounded Mismatch Investigator agent.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from spectract import config
from spectract.bundle import load_bundle
from spectract.checks.context import CheckContext
from spectract.checks.investigator import classify_probe_run, run_investigator, validate_probe_ast
from spectract.decision import decide
from spectract.llm.base import (
    LLMClient,
    TokenUsage,
    ToolCall,
    ToolStepResult,
    build_client,
    estimate_cost,
    get_llm,
)
from spectract.llm.openai_client import OpenAIClient
from spectract.llm.openrouter_client import ENDPOINTS
from spectract.llm.vllm_client import VLLMClient
from spectract.models import ArtifactType, EvidenceKind
from spectract.pipeline import analyze
from spectract.runner import TestCase as _TestCase
from spectract.runner import TestRun as _TestRun
from spectract.runner import make_workspace, remove_workspace, run_probe_pytest

DATASET = Path(__file__).resolve().parents[2] / "dataset" / "generated"


@contextmanager
def _override(**values):
    old = {k: getattr(config.settings, k) for k in values}
    for k, v in values.items():
        object.__setattr__(config.settings, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            object.__setattr__(config.settings, k, v)


# --------------------------------------------------------------------------- 1. OpenAI (gpt-6-luna) & vLLM SDK tests
def test_estimate_cost_gpt6_luna_and_long_context():
    # Standard tier (<=272k input): $0.10/1M input, $0.01/1M cached, $0.50/1M output
    c1 = estimate_cost("gpt-6-luna", input_tokens=100_000, output_tokens=100_000, cached_tokens=0, provider="openai")
    assert abs(c1 - 0.06) < 1e-6
    # Cached discount (<=272k input): 50k uncached ($0.005) + 50k cached ($0.0005) = $0.0055
    c2 = estimate_cost("gpt-6-luna", input_tokens=100_000, output_tokens=0, cached_tokens=50_000, provider="openai")
    assert abs(c2 - 0.0055) < 1e-6
    # Long-context tier (>272k input): 2x input ($0.20/1M) + 1.5x output ($0.75/1M) = $0.95
    c3 = estimate_cost("gpt-6-luna", input_tokens=1_000_000, output_tokens=1_000_000, cached_tokens=0, provider="openai")
    assert abs(c3 - 0.95) < 1e-6
    # Local vLLM / Ollama are $0
    assert estimate_cost("gpt-6-luna", 500_000, 100_000, 0, provider="vllm") == 0.0
    assert estimate_cost("qwen3", 500_000, 100_000, 0, provider="ollama") == 0.0


def test_openai_client_responses_api_structured_and_tools():
    client = OpenAIClient(api_key="sk-test", check_model="gpt-6-luna", link_model="gpt-6-luna")
    assert client.url == ENDPOINTS["openai"]
    assert client.check_model == "gpt-6-luna"

    recorded_kwargs: list[dict[str, Any]] = []

    def fake_create(**kwargs):
        recorded_kwargs.append(kwargs)
        if "tools" in kwargs:
            return SimpleNamespace(
                output_text="",
                output=[SimpleNamespace(type="function_call", call_id="fc_1", name="list_symbols", arguments='{"path": "src/a.py"}')],
                usage=SimpleNamespace(
                    input_tokens=1000, output_tokens=200,
                    input_tokens_details=SimpleNamespace(cached_tokens=500),
                    output_tokens_details=SimpleNamespace(reasoning_tokens=80),
                ),
            )
        return SimpleNamespace(
            output_text='{"ok": true}',
            output=[],
            usage=SimpleNamespace(
                input_tokens=400, output_tokens=50,
                input_tokens_details=SimpleNamespace(cached_tokens=0),
                output_tokens_details=SimpleNamespace(reasoning_tokens=0),
            ),
        )

    client.client = SimpleNamespace(responses=SimpleNamespace(create=fake_create))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}

    # Structured call with confirm_links -> reasoning effort defaults to "none"
    res = client.structured("sys", "usr", schema, purpose="confirm_links")
    assert res == {"ok": True}
    assert recorded_kwargs[0]["reasoning"] == {"effort": "none"}
    assert recorded_kwargs[0]["text"]["format"]["type"] == "json_schema"

    # Tool-calling turn on Responses API with reasoning enabled
    step = client.tool_step(
        "sys",
        [{"role": "user", "content": "inspect src/a.py"}],
        [{"name": "list_symbols", "description": "list", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}],
        reasoning_effort="medium",
    )
    assert len(step.tool_calls) == 1
    assert step.tool_calls[0].name == "list_symbols"
    assert step.tool_calls[0].arguments == {"path": "src/a.py"}
    assert recorded_kwargs[1]["reasoning"] == {"effort": "medium"}
    assert step.usage.reasoning_tokens == 80
    assert step.usage.cached_tokens == 500
    totals = client.usage_summary()
    assert totals["calls"] == 2
    assert totals["total_tokens"] == 1650
    assert totals["estimated_cost_usd"] > 0


def test_vllm_client_guided_json_fallback_and_zero_cost():
    client = VLLMClient(api_key="EMPTY", check_model="Qwen/Qwen3-32B", link_model="Qwen/Qwen3-32B", base_url="http://localhost:8000/v1")
    calls: list[dict[str, Any]] = []

    def fake_chat_create(**kwargs):
        calls.append(kwargs)
        if "response_format" in kwargs:
            raise RuntimeError("400 response_format json_schema unsupported")
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}', tool_calls=None))],
            usage=SimpleNamespace(prompt_tokens=300, completion_tokens=40),
        )

    client.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fake_chat_create)))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    out = client.structured("sys", "usr", schema, purpose="test")
    assert out == {"ok": True}
    assert "extra_body" in calls[1] and "guided_json" in calls[1]["extra_body"]
    assert client.usage_summary()["estimated_cost_usd"] == 0.0


def test_get_llm_supports_openai_and_vllm():
    with _override(openai_api_key="sk-cli-test", openai_check_model="gpt-6-luna", openai_link_model="gpt-6-luna"):
        oa = get_llm("openai")
        assert isinstance(oa, OpenAIClient) and oa.check_model == "gpt-6-luna"

    vl = get_llm("vllm")
    assert isinstance(vl, VLLMClient)
    assert isinstance(build_client("openai", "sk-x", "gpt-6-luna", "gpt-6-luna"), OpenAIClient)


# --------------------------------------------------------------------------- 2. Probe AST gate, taxonomy & sandbox tests
def test_validate_probe_ast_blocks_unsafe_and_empty_probes():
    dummy_ctx = CheckContext(bundle=load_bundle(DATASET / "T1-loyalty-discount__code_bug")) if DATASET.exists() else None
    assert validate_probe_ast("def test_x():\n    assert 1 + 1 == 2\n", dummy_ctx)[0] is True  # type: ignore[arg-type]
    assert validate_probe_ast("def test_x():\n    pass\n", dummy_ctx)[0] is False  # type: ignore[arg-type]
    assert validate_probe_ast("def test_x():\n    assert True\n", dummy_ctx)[0] is False  # type: ignore[arg-type]
    assert validate_probe_ast("import os\ndef test_x():\n    assert os.getcwd()\n", dummy_ctx)[0] is False  # type: ignore[arg-type]
    assert validate_probe_ast("import subprocess\ndef test_x():\n    assert 1 == 2\n", dummy_ctx)[0] is False  # type: ignore[arg-type]
    assert validate_probe_ast("def test_x():\n    open('/etc/passwd')\n    assert 1 == 2\n", dummy_ctx)[0] is False  # type: ignore[arg-type]


def test_classify_probe_run_distinguishes_broken_from_falsified():
    broken = _TestRun(ok=True, returncode=1, cases=[_TestCase("p::t", "_spectract_probes/p.py", "t", "error", "ImportError: cannot import name 'foo'")],
                      output="ImportError: cannot import name 'foo'")
    assert classify_probe_run(broken, "src")[0] == "BROKEN_PROBE"

    type_err_in_probe = _TestRun(
        ok=True, returncode=1,
        cases=[_TestCase("p::t", "_spectract_probes/p.py", "t", "failed", "TypeError: missing 1 required positional argument")],
        output="_spectract_probes/test_p1.py:5: TypeError: missing 1 required positional argument",
    )
    assert classify_probe_run(type_err_in_probe, "src")[0] == "BROKEN_PROBE"

    assertion = _TestRun(
        ok=True, returncode=1,
        cases=[_TestCase("p::t", "_spectract_probes/p.py", "t", "failed", "AssertionError: assert Decimal('1') == Decimal('1.50')")],
        output="E       AssertionError: assert Decimal('1') == Decimal('1.50')",
    )
    assert classify_probe_run(assertion, "src")[0] == "FALSIFIED_CANDIDATE"

    did_not_raise = _TestRun(
        ok=True, returncode=1,
        cases=[_TestCase("p::t", "_spectract_probes/p.py", "t", "failed", "Failed: DID NOT RAISE <class 'CouponError'>")],
        output="Failed: DID NOT RAISE <class 'CouponError'>",
    )
    assert classify_probe_run(did_not_raise, "src")[0] == "FALSIFIED_CANDIDATE"


def test_probe_sandbox_enforces_readonly_src():
    files = {
        "src/mod.py": "VAL = 1\n",
        "_spectract_probes/test_write.py": (
            "def test_cannot_write():\n"
            "    try:\n"
            "        with open('src/mod.py', 'w') as fh:\n"
            "            fh.write('hacked')\n"
            "        wrote = True\n"
            "    except PermissionError:\n"
            "        wrote = False\n"
            "    assert not wrote\n"
        ),
    }
    work = make_workspace(files)
    try:
        run = run_probe_pytest(work, "_spectract_probes/test_write.py", src_dir="src", timeout=10)
    finally:
        remove_workspace(work)
    assert run.all_passed


# --------------------------------------------------------------------------- 3. End-to-end Mismatch Investigator on T1__code_bug
class _ScriptedProbeLLM(LLMClient):
    """Deterministic mock LLM that first tries a broken probe, then repairs it to catch T1__code_bug."""

    name = "mock-openai"
    check_model = "gpt-6-luna"
    link_model = "gpt-6-luna"

    def __init__(self, mode: str = "catch_t1_bug") -> None:
        self.mode = mode
        self.turn = 0
        self.tool_turns = 0

    def _complete_json(self, system: str, user: str, schema: dict, model: str) -> dict:
        if "valid_oracle" in schema.get("properties", {}):
            return {"valid_oracle": True, "reason": "10% of 55.50 EUR is 5.55 EUR per BR-1/FR-1."}
        if "verdicts" in schema.get("properties", {}):
            return {"verdicts": []}
        return {"findings": []}

    def _complete_json_with_usage(self, system, user, schema, model, purpose="", reasoning_effort=None):
        u = TokenUsage(input_tokens=200, output_tokens=50, estimated_cost_usd=0.000045)
        return self._complete_json(system, user, schema, model), u

    def tool_step(self, system, messages, tools, model=None, reasoning_effort=None, purpose="tool_step"):
        self.tool_turns += 1
        usage = TokenUsage(input_tokens=500, output_tokens=120, reasoning_tokens=40, estimated_cost_usd=0.00011)
        self._record_usage(usage)

        if self.mode == "exhaust_budget":
            return ToolStepResult(
                tool_calls=[ToolCall(id=f"c{self.tool_turns}", name="read_spec", arguments={"req_ids": ["FR-1"]})],
                usage=usage,
            )

        if self.tool_turns == 1:
            return ToolStepResult(
                tool_calls=[ToolCall(id="c1", name="list_symbols", arguments={"path": "src/shopcore/pricing.py"})],
                usage=usage,
            )
        if self.tool_turns == 2:
            # First attempt intentionally has a wrong import (must be classified BROKEN_PROBE, never flagged!)
            bad_probe = (
                "from shopcore.pricing import nonexistent_fn\n"
                "def test_bad():\n"
                "    assert nonexistent_fn() == 1\n"
            )
            return ToolStepResult(
                tool_calls=[ToolCall(id="c2", name="run_probe_test", arguments={
                    "test_name": "test_bad", "code": bad_probe, "requirement_ids": ["FR-1"], "style": "unit",
                })],
                usage=usage,
            )
        if self.tool_turns == 3:
            # Repaired probe testing fractional subtotal 55.50 EUR -> expects 5.55 EUR, buggy code returns 5
            good_probe = (
                "from decimal import Decimal\n"
                "from shopcore.models import Item, Order\n"
                "from shopcore.pricing import loyalty_discount\n\n"
                "def test_gold_fractional_discount():\n"
                "    order = Order(items=[Item(sku='A', unit_price=Decimal('55.50'), quantity=1)], customer_tier='gold')\n"
                "    assert loyalty_discount(order) == Decimal('5.55')\n"
            )
            return ToolStepResult(
                tool_calls=[ToolCall(id="c3", name="run_probe_test", arguments={
                    "test_name": "test_gold_fractional_discount", "code": good_probe,
                    "requirement_ids": ["FR-1"], "style": "unit",
                })],
                usage=usage,
            )
        # Inspect last tool output to pick up verified_probe_id
        last = messages[-1]["content"]
        pid = __import__("json").loads(last).get("verified_probe_id", "")
        return ToolStepResult(
            tool_calls=[ToolCall(id="c4", name="conclude", arguments={
                "status": "FALSIFIED" if pid else "NO_BUG_FOUND",
                "summary": "Gold 10% discount truncates 5.55 EUR to 5 EUR (whole euros) violating FR-1.",
                "requirement_ids": ["FR-1"],
                "verified_probe_id": pid,
            })],
            usage=usage,
        )


@pytest.mark.skipif(not DATASET.exists(), reason="run dataset/build_dataset.py first")
def test_investigator_catches_t1_code_bug_in_lean_profile():
    llm = _ScriptedProbeLLM(mode="catch_t1_bug")
    with _override(probe_max_targets=1):
        report = analyze(DATASET / "T1-loyalty-discount__code_bug", llm=llm, use_cache=False)

    probe_findings = [f for f in report.findings if f.check == "probe_investigator"]
    assert len(probe_findings) == 1
    pf = probe_findings[0]
    assert pf.kind == EvidenceKind.REPRODUCIBLE
    assert pf.severity == "high"
    assert pf.evidence_type == "probe"
    assert pf.probe_code and "55.50" in pf.probe_code
    assert pf.probe_output and "5.55" in pf.probe_output
    assert report.llm_usage and report.llm_usage["total_tokens"] > 0

    # Previously T1__code_bug slipped into TRUST under lean & balanced; now it is caught as JUDGE!
    for profile in ("strict", "balanced", "lean"):
        code_v = next(v for v in decide(report, profile).verdicts if v.artifact == ArtifactType.CODE)
        assert code_v.decision == "JUDGE"


@pytest.mark.skipif(not DATASET.exists(), reason="run dataset/build_dataset.py first")
def test_investigator_budget_exhaustion_yields_unknown_no_false_positive():
    b = load_bundle(DATASET / "T1-loyalty-discount__correct")
    ctx = CheckContext(bundle=b, llm=_ScriptedProbeLLM(mode="exhaust_budget"))
    ctx.results["execute_code"] = True
    with _override(probe_max_targets=1, probe_max_steps=2):
        res = run_investigator(ctx)
    assert res["ran"] is True
    assert res["verified"] == 0
    assert res["unknown"] >= 1
    assert not [f for f in ctx.findings if f.check == "probe_investigator"]


@pytest.mark.skipif(not DATASET.exists(), reason="run dataset/build_dataset.py first")
def test_investigator_skips_when_execute_code_false():
    b = load_bundle(DATASET / "T1-loyalty-discount__correct")
    ctx = CheckContext(bundle=b, llm=_ScriptedProbeLLM(mode="catch_t1_bug"))
    ctx.results["execute_code"] = False
    res = run_investigator(ctx)
    assert res["ran"] is False
    assert any(n.check == "probe_investigator" for n in ctx.not_checked)
