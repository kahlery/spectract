import os
import sqlite3
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["SPECTRACT_DATA_DIR"] = _tmp
os.environ["SPECTRACT_LLM_PROVIDER"] = "none"
os.environ["SPECTRACT_GITHUB_POLL_SECONDS"] = "0"
os.environ["SPECTRACT_ENV_FILE"] = "/dev/null"
os.environ.pop("OPENROUTER_API_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

from spectract import config  # noqa: E402
from spectract.api import app  # noqa: E402
from spectract.github import _feature_dir  # noqa: E402
from spectract.llm import get_llm  # noqa: E402


def test_health_and_profiles():
    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"
        assert set(client.get("/api/profiles").json()) == {"strict", "balanced", "lean"}
        assert client.get("/api/mrs/does-not-exist").status_code == 404


def test_byok_switch_and_encryption():
    with TestClient(app) as client:
        key = "sk-or-v1-abcdefabcdef0123456789"
        r = client.put("/api/settings/llm", json={"enabled": False, "provider": "openrouter", "api_key": key}).json()
        assert r["has_key"] and key not in str(r)  # never echoed back
        assert get_llm() is None  # switched off wins over a stored key
        client.put("/api/settings/llm", json={"enabled": True, "provider": "openrouter"})
        assert get_llm().name == "openrouter"  # key kept when not re-sent
        raw = sqlite3.connect(f"{_tmp}/test.db").execute("select secret from settings where key='llm'").fetchone()[0]
        assert key not in raw  # encrypted at rest
        r = client.put("/api/settings/llm", json={"enabled": True, "provider": "anthropic"}).json()
        assert not r["has_key"]  # an OpenRouter key is never sent to another provider
        assert get_llm() is None


def test_access_token():
    object.__setattr__(config.settings, "access_token", "s3cret")  # Settings is a frozen dataclass
    try:
        with TestClient(app) as client:
            assert client.get("/api/health").status_code == 200
            assert client.get("/api/mrs").status_code == 401
            assert client.get("/api/mrs", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    finally:
        object.__setattr__(config.settings, "access_token", "")


def test_feature_dir_prefers_changed_spec(tmp_path: Path):
    (tmp_path / "specs" / "001-a").mkdir(parents=True)
    (tmp_path / "specs" / "001-a" / "spec.md").write_text("x")
    changed = ["src/app.py", "specs/002-b/spec.md", "specs/002-b/tasks.md"]
    assert _feature_dir(changed, "specs", tmp_path) == "specs/002-b"
    assert _feature_dir(["src/app.py"], "specs", tmp_path) == "specs/001-a"
