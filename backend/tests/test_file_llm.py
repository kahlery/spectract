import json

import pytest

from spectract.checks.llm_checks import FINDINGS_SCHEMA
from spectract.llm import get_llm
from spectract.llm.base import LINK_SCHEMA
from spectract.llm.file_client import AnswerPending, FileLLMClient, prompt_key, schema_errors


def test_missing_answer_writes_prompt_and_raises(tmp_path):
    llm = FileLLMClient(tmp_path)
    with pytest.raises(AnswerPending):
        llm.structured("sys", "user text", FINDINGS_SCHEMA, purpose="llm_spec_review")
    files = list((tmp_path / "prompts").glob("*.json"))
    assert len(files) == 1
    prompt = json.loads(files[0].read_text())
    assert prompt["key"] == prompt_key("check", "sys", "user text", FINDINGS_SCHEMA) == files[0].stem
    assert (prompt["purpose"], prompt["role"], prompt["system"], prompt["user"]) == \
        ("llm_spec_review", "check", "sys", "user text")
    assert prompt["schema"] == FINDINGS_SCHEMA


def test_answer_is_replayed_and_validated(tmp_path):
    llm = FileLLMClient(tmp_path)
    key = prompt_key("check", "s", "u", FINDINGS_SCHEMA)
    (tmp_path / "answers").mkdir()
    (tmp_path / "answers" / f"{key}.json").write_text('{"findings": []}')
    assert llm.structured("s", "u", FINDINGS_SCHEMA, purpose="x") == {"findings": []}
    (tmp_path / "answers" / f"{key}.json").write_text('{"findings": [{"artifact": "code"}]}')
    with pytest.raises(ValueError, match="schema"):
        llm.structured("s", "u", FINDINGS_SCHEMA)
    (tmp_path / "answers" / f"{key}.json").write_text("not json")
    with pytest.raises(ValueError, match="JSON"):
        llm.structured("s", "u", FINDINGS_SCHEMA)


def test_confirm_links_uses_link_role(tmp_path):
    llm = FileLLMClient(tmp_path)
    items = [{"index": 0, "requirement": "FR-1: x", "artifact": "code", "content": "def f(): pass"}]
    assert llm.confirm_links(items) == []  # pending: swallowed, no verdicts
    prompt = json.loads(next((tmp_path / "prompts").glob("*.json")).read_text())
    assert (prompt["role"], prompt["purpose"]) == ("link", "confirm_links")
    (tmp_path / "answers").mkdir()
    (tmp_path / "answers" / f"{prompt['key']}.json").write_text('{"verdicts": [{"index": 0, "related": true}]}')
    assert llm.confirm_links(items) == [{"index": 0, "related": True}]


def test_schema_errors_and_provider(tmp_path, monkeypatch):
    assert schema_errors({"verdicts": [{"index": 1, "related": False}]}, LINK_SCHEMA) == []
    assert schema_errors({"verdicts": [{"index": True, "related": False}]}, LINK_SCHEMA)
    monkeypatch.setenv("SPECTRACT_LLM_FILE_DIR", str(tmp_path))
    llm = get_llm("file")
    assert isinstance(llm, FileLLMClient) and llm.dir == tmp_path
    assert "Claude Code subagents" in llm.check_model and llm.cacheable is False
