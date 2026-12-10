"""Community setup must not inherit the maintainer's account or private bindings."""

import importlib.metadata
import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import pytest

from garmin_ai_coach import __version__
from garmin_ai_coach.config import Settings
from garmin_ai_coach.models import AthleteProfile

ROOT = Path(__file__).resolve().parents[1]


def test_installed_version_matches_runtime_version():
    assert __version__ == importlib.metadata.version("garmin-ai-coach")


def packager():
    spec = importlib.util.spec_from_file_location(
        "plugin_packager", ROOT / "scripts/package_chatgpt_plugin.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_new_install_has_neutral_defaults(monkeypatch):
    monkeypatch.delenv("COACH_TIMEZONE", raising=False)
    monkeypatch.delenv("COACH_GARMIN_ENABLED", raising=False)
    monkeypatch.delenv("COACH_GARMIN_PERSONAL_API_KEY", raising=False)
    settings = Settings(_env_file=None)
    assert settings.timezone == "UTC"
    assert not settings.garmin_enabled
    assert settings.garmin_personal_api_key is None
    profile = AthleteProfile.model_validate_json((ROOT / "config/athlete.example.json").read_text())
    assert profile.timezone == "UTC"
    assert profile.cycling_ftp_w is None
    assert profile.age_years is None
    assert not profile.race_goals and not profile.schedule_constraints
    assert not profile.recently_returned_from_illness


def test_packaging_requires_an_explicit_tunnel(monkeypatch):
    module = packager()
    monkeypatch.setattr(sys, "argv", ["package_chatgpt_plugin.py"])
    with pytest.raises(SystemExit) as error:
        module.main()
    assert error.value.code == 2


def test_packaging_inserts_only_the_callers_binding(tmp_path, monkeypatch):
    module = packager()
    original = {name: (module.SOURCE / name).read_bytes() for name in module.EXPECTED}
    monkeypatch.setattr(module, "ROOT", tmp_path)
    ident = "tunnel_" + "a" * 32
    monkeypatch.setattr(sys, "argv", ["package_chatgpt_plugin.py", "--tunnel-id", ident])
    module.main()
    with zipfile.ZipFile(tmp_path / "dist/garmin-ai-coach-chatgpt.zip") as archive:
        assert set(archive.namelist()) == module.EXPECTED
        for name in ("mcp.json", ".mcp.json"):
            binding = json.loads(archive.read(name))["mcpServers"]["garmin-ai-coach"]
            assert binding["extensions"]["com.openai"]["tunnelId"] == ident
    assert {name: (module.SOURCE / name).read_bytes() for name in module.EXPECTED} == original
    for name in ("mcp.json", ".mcp.json"):
        assert "YOUR_GARMIN_TUNNEL_ID" in (module.SOURCE / name).read_text()


@pytest.mark.parametrize("ident", ["YOUR_GARMIN_TUNNEL_ID", "../private", "tunnel_" + "z" * 32])
def test_packaging_rejects_placeholder_or_invalid_binding(ident, tmp_path, monkeypatch):
    module = packager()
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["package_chatgpt_plugin.py", "--tunnel-id", ident])
    with pytest.raises(SystemExit) as error:
        module.main()
    assert error.value.code == 2
    assert not (tmp_path / "dist").exists()
