import hashlib
import json
import os
import sys

import pytest
from mcp import Client, StdioServerParameters

from garmin_ai_coach.server import create_server

TOOLS = {
    "get_athlete_profile",
    "get_recent_activities",
    "get_activity_details",
    "get_training_summary",
    "get_recovery_metrics",
    "get_cycling_analysis",
    "get_running_analysis",
    "get_swimming_analysis",
    "get_training_load",
    "get_data_quality_status",
}


@pytest.mark.asyncio
async def test_all_ten_tools_protocol_and_read_only(populated, settings):
    before = hashlib.sha256(populated.path.read_bytes()).hexdigest()
    async with Client(create_server(settings)) as client:
        listed = await client.list_tools()
        assert {t.name for t in listed.tools} == TOOLS
        for tool in listed.tools:
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False
        response = await client.call_tool("get_recent_activities", {"as_of": "2026-11-28"})
        assert not response.is_error
        ident = response.structured_content["data"][0]["id"]
        for name in sorted(TOOLS):
            args = {"activity_id": ident} if name == "get_activity_details" else {}
            if name not in {
                "get_athlete_profile",
                "get_activity_details",
                "get_data_quality_status",
            }:
                args["as_of"] = "2026-11-28"
            result = await client.call_tool(name, args)
            assert not result.is_error, name
            assert "error" not in result.structured_content, (name, result.structured_content)
            assert "generated_at" in result.structured_content
    assert hashlib.sha256(populated.path.read_bytes()).hexdigest() == before


@pytest.mark.asyncio
async def test_stdio_subprocess_and_secrets(populated, settings):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "garmin_ai_coach.server", "--data-dir", str(settings.data_dir)],
        env={**os.environ, "COACH_GARMIN_PERSONAL_API_KEY": "SYNTHETIC-SECRET-DO-NOT-EXPOSE"},
    )
    async with Client(params) as client:
        listed = await client.list_tools()
        assert len(listed.tools) == 10
        result = await client.call_tool("get_data_quality_status")
        assert result.structured_content["data"]["activities"] == 1
        assert "SYNTHETIC-SECRET-DO-NOT-EXPOSE" not in json.dumps(result.structured_content)


@pytest.mark.asyncio
async def test_mcp_bounds_and_unknown_activity(db, settings):
    async with Client(create_server(settings)) as client:
        result = await client.call_tool("get_recent_activities", {"limit": 1001})
        assert result.is_error
        result = await client.call_tool("get_activity_details", {"activity_id": "missing"})
        assert result.structured_content["error"]["code"] == "request_rejected"


@pytest.mark.asyncio
async def test_loopback_streamable_http_transport(populated, settings):
    import asyncio
    import socket
    import subprocess

    import httpx

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "garmin_ai_coach.server",
            "--transport",
            "streamable-http",
            "--port",
            str(port),
            "--data-dir",
            str(settings.data_dir),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        url = f"http://127.0.0.1:{port}/mcp"
        async with httpx.AsyncClient(trust_env=False) as probe:
            for _ in range(100):
                if process.poll() is not None:
                    pytest.fail("Local HTTP server exited before readiness.")
                try:
                    response = await probe.head(url, timeout=0.2)
                    if response.status_code < 500:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(0.05)
            else:
                pytest.fail("Local HTTP server startup timed out.")
        async with Client(url, read_timeout_seconds=5) as client:
            assert len((await client.list_tools()).tools) == 10
            result = await client.call_tool("get_data_quality_status")
            assert result.structured_content["data"]["activities"] == 1
    finally:
        process.terminate()
        process.wait(timeout=10)
