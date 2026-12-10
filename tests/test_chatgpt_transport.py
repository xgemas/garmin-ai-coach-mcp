import asyncio
import json
import secrets
import socket
import subprocess
import sys
from types import SimpleNamespace

import httpx
import pytest

from garmin_ai_coach.db import CoachError
from garmin_ai_coach.transport import BearerGateway, reader_settings
from garmin_ai_coach.tunnel import (
    EXPECTED_TOOLS,
    clean_environment,
    configured_runtime_key,
    supervise,
    tunnel_command,
    tunnel_health,
    validate_tunnel_id,
    verify_local,
)


def test_runtime_key_reads_dedicated_setting_without_exporting(tmp_path, monkeypatch):
    monkeypatch.delenv("COACH_OPENAI_TUNNEL_API_KEY", raising=False)
    path = tmp_path / ".env"
    path.write_text(
        "COACH_OPENAI_TUNNEL_API_KEY=synthetic-${UNCHANGED}\nCOACH_GARMIN_PERSONAL_API_KEY=synthetic-garmin\n"
    )
    assert configured_runtime_key(path) == "synthetic-${UNCHANGED}"
    assert "COACH_OPENAI_TUNNEL_API_KEY" not in clean_environment()
    monkeypatch.setenv("COACH_OPENAI_TUNNEL_API_KEY", "synthetic-override")
    assert configured_runtime_key(path) == "synthetic-override"
    monkeypatch.setenv("COACH_OPENAI_TUNNEL_API_KEY", "sk-admin-synthetic")
    with pytest.raises(CoachError, match="restricted runtime"):
        configured_runtime_key(path)


def test_runtime_key_never_uses_garmin_key(tmp_path, monkeypatch):
    monkeypatch.delenv("COACH_OPENAI_TUNNEL_API_KEY", raising=False)
    path = tmp_path / ".env"
    path.write_text("COACH_GARMIN_PERSONAL_API_KEY=synthetic-garmin\n")
    assert configured_runtime_key(path) == ""


def test_reader_settings_do_not_load_credentials(settings, monkeypatch):
    monkeypatch.setenv("COACH_GARMIN_PERSONAL_API_KEY", "SYNTHETIC-GARMIN-SECRET")
    monkeypatch.setenv("COACH_GARMIN_ENABLED", "true")
    result = reader_settings(settings.data_dir)
    assert result.garmin_personal_api_key is None
    assert result.garmin_enabled is False


def test_child_environment_is_allowlisted(monkeypatch):
    for name in (
        "CONTROL_PLANE_API_KEY",
        "OPENAI_ADMIN_KEY",
        "COACH_GARMIN_PERSONAL_API_KEY",
        "HTTP_PROXY",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
    ):
        monkeypatch.setenv(name, "SYNTHETIC-SECRET")
    env = clean_environment()
    assert "SYNTHETIC-SECRET" not in env.values()


def test_tunnel_is_separate_and_command_contains_only_secret_references():
    command = tunnel_command("tunnel_" + "a" * 32, 8766, 8767)
    assert "env:CONTROL_PLANE_API_KEY" in command
    assert "Authorization: env:GARMIN_MCP_AUTHORIZATION" in command
    assert "--cloudflared.managed=false" in command
    assert "--mcp.oauth-discovery" in command
    assert len(EXPECTED_TOOLS) == 10
    for value in ("", "invalid", "tunnel_../unsafe", "tunnel_" + "z" * 32):
        with pytest.raises(CoachError):
            validate_tunnel_id(value)


def test_weak_gateway_token_rejected():
    with pytest.raises(ValueError):
        BearerGateway(None, "weak")


@pytest.mark.parametrize(
    ("http_status", "failures", "last_success", "startup_status", "ready", "error_code"),
    [
        (401, 661, 0, 200, False, "openai_poll_authentication_failed"),
        (403, 1, 999, 200, False, "openai_poll_authentication_failed"),
        (429, 1, 999, 200, False, "openai_poll_rate_limited"),
        (None, 0, 0, 200, False, None),
        (200, 0, 999, 200, True, None),
        (200, 0, 909, 200, False, None),
        (500, 1, 999, 200, False, None),
        (200, 0, 999, 503, False, None),
        (200, 0, "NaN", 200, False, None),
    ],
)
def test_tunnel_requires_recent_successful_poll(
    monkeypatch, http_status, failures, last_success, startup_status, ready, error_code
):
    monkeypatch.setattr("garmin_ai_coach.tunnel.time.time", lambda: 1000)

    def respond(request):
        if request.url.path == "/readyz":
            return httpx.Response(startup_status, text="ready")
        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={
                    "components": {
                        "control-plane": {
                            "details": {
                                "http_status": http_status,
                                "consecutive_failures": failures,
                                "last_error": "SYNTHETIC-SECRET-MUST-NOT-LEAK",
                            }
                        }
                    }
                },
            )
        assert request.url.path == "/metrics"
        return httpx.Response(
            200,
            text="commands_poll_last_successful_timestamp_seconds"
            f'{{otel_scope_name="controlplane"}} {last_success}\n',
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        result = tunnel_health(http, "http://127.0.0.1:8767")
    assert result["ready"] is ready
    assert result["error_code"] == error_code
    assert "SYNTHETIC-SECRET" not in json.dumps(result)


def test_supervisor_stops_rejected_credentials_without_false_ready(
    populated, settings, monkeypatch
):
    owned = SimpleNamespace(closed=False)
    owned.start = lambda *_: SimpleNamespace(pid=12345, poll=lambda: None)

    def close():
        owned.closed = True

    owned.close = close
    monkeypatch.setattr("garmin_ai_coach.tunnel.OwnedProcesses", lambda: owned)

    async def verify(*_):
        return {"discovered_tools": sorted(EXPECTED_TOOLS), "database_ready": True}

    monkeypatch.setattr("garmin_ai_coach.tunnel.verify_local", verify)

    def respond(request):
        if request.method == "POST":
            return httpx.Response(401)
        if request.url.path in ("/readyz", "/healthz"):
            return httpx.Response(200, text="ready")
        assert request.url.path == "/health"
        return httpx.Response(
            200,
            json={
                "components": {
                    "control-plane": {
                        "details": {"http_status": 401, "last_error": "SYNTHETIC-SECRET"}
                    }
                }
            },
        )

    original_client = httpx.Client
    monkeypatch.setattr(
        "garmin_ai_coach.tunnel.httpx.Client",
        lambda **_: original_client(transport=httpx.MockTransport(respond)),
    )
    with pytest.raises(CoachError, match="OpenAI tunnel polling rejected.*401"):
        supervise("tunnel_" + "a" * 32, "SYNTHETIC-SECRET", settings.data_dir)
    status_text = (settings.data_dir / "chatgpt_tunnel_status.json").read_text()
    status = json.loads(status_text)
    assert status["ready"] is False
    assert status["phase"] == "authentication_failed"
    assert status["control_plane_poll_verified"] is False
    assert owned.closed
    assert "SYNTHETIC-SECRET" not in status_text


@pytest.mark.asyncio
async def test_authenticated_gateway_protocol_and_no_secrets(populated, settings):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    token = secrets.token_urlsafe(32)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "garmin_ai_coach.transport",
            "--port",
            str(port),
            "--data-dir",
            str(settings.data_dir),
        ],
        env=clean_environment()
        | {"GARMIN_MCP_LOCAL_BEARER": token, "COACH_GARMIN_PERSONAL_API_KEY": "SYNTHETIC-SECRET"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        async with httpx.AsyncClient(trust_env=False) as http:
            for _ in range(100):
                if process.poll() is not None:
                    pytest.fail("Gateway exited before startup.")
                try:
                    if (
                        await http.get(f"http://127.0.0.1:{port}/healthz", timeout=0.2)
                    ).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.05)
            else:
                pytest.fail("Gateway startup timed out.")
            url = f"http://127.0.0.1:{port}/mcp"
            assert (await http.post(url, json={})).status_code == 401
            assert (
                await http.post(url, json={}, headers={"Authorization": "Bearer bad"})
            ).status_code == 401
            result = await verify_local(url, token)
            assert set(result["discovered_tools"]) == EXPECTED_TOOLS
            assert result["read_only_tools_verified"]
            assert "SYNTHETIC-SECRET" not in str(result)
    finally:
        process.terminate()
        process.wait(timeout=10)
