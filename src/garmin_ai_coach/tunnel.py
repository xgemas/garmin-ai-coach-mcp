"""Foreground Garmin-only Secure MCP Tunnel supervisor. Never stores API keys."""

import argparse
import asyncio
import getpass
import json
import math
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import warnings
from pathlib import Path
from typing import Any

import httpx
import httpx2
from dotenv import dotenv_values
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from .db import CoachError, Database, now_iso

ROOT = Path(os.environ.get("COACH_PROJECT_DIR", Path.cwd())).resolve()
CLIENT = Path(
    os.environ.get("COACH_TUNNEL_CLIENT") or shutil.which("tunnel-client") or "tunnel-client"
)
EXPECTED_TOOLS = frozenset(
    {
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
)


def validate_tunnel_id(value: str) -> str:
    if not re.fullmatch(r"tunnel_[a-f0-9]{32}", value):
        raise CoachError(
            "Supply your own dedicated Garmin tunnel ID: tunnel_ plus 32 hexadecimal characters."
        )
    return value


def clean_environment() -> dict[str, str]:
    allowed = {
        "HOME",
        "LANG",
        "LC_ALL",
        "SYSTEMROOT",
        "WINDIR",
        "PATH",
        "PATHEXT",
        "TEMP",
        "TMP",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
    }
    return {key: value for key, value in os.environ.items() if key.upper() in allowed}


def configured_runtime_key(env_path: Path = ROOT / ".env") -> str:
    """Read only the dedicated runtime setting, without exporting file secrets."""
    key = os.environ.get("COACH_OPENAI_TUNNEL_API_KEY", "").strip()
    if not key and env_path.is_file():
        key = (
            dotenv_values(env_path, interpolate=False).get("COACH_OPENAI_TUNNEL_API_KEY") or ""
        ).strip()
    if key.startswith("sk-admin-"):
        raise CoachError("Use a restricted runtime API key; never use an admin key here.")
    return key


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def tunnel_command(tunnel_id: str, mcp_port: int, health_port: int) -> list[str]:
    validate_tunnel_id(tunnel_id)
    return [
        str(CLIENT),
        "run",
        "--control-plane.tunnel-id",
        tunnel_id,
        "--control-plane.api-key",
        "env:CONTROL_PLANE_API_KEY",
        "--control-plane.poll-channel",
        "main",
        "--mcp.server-url",
        f"url=http://127.0.0.1:{mcp_port}/mcp,channel=main",
        "--mcp.extra-headers",
        "Authorization: env:GARMIN_MCP_AUTHORIZATION",
        "--mcp.discovery-extra-headers",
        "Authorization: env:GARMIN_MCP_AUTHORIZATION",
        "--mcp.oauth-discovery",
        "disabled",
        "--health.listen-addr",
        f"127.0.0.1:{health_port}",
        "--allow-remote-ui=false",
        "--open-web-ui=false",
        "--cloudflared.managed=false",
        "--log.level",
        "error",
        "--log.format",
        "json",
        "--log.file",
        "stdout",
        "--log.http-raw-unsafe=false",
        "--harpoon.capture-payloads=false",
        "--tracing.enabled=false",
        "--admin-ui.log-buffer-events",
        "1",
    ]


def tunnel_health(http: httpx.Client, base_url: str) -> dict[str, Any]:
    """Require recent successful OpenAI polling, not only the startup readiness gate.

    The client's /readyz can return 200 while every control-plane poll is rejected.
    Export only fixed diagnostic fields; upstream error messages may contain secrets.
    """
    startup_ready = http.get(base_url + "/readyz").status_code == 200
    response = http.get(base_url + "/health?details=true")
    response.raise_for_status()
    document = response.json()
    control = document.get("components", {}).get("control-plane", {}).get("details", {})
    http_status = control.get("http_status")
    failures = control.get("consecutive_failures", 0)
    result: dict[str, Any] = {
        "ready": False,
        "startup_ready": startup_ready,
        "control_plane_poll_verified": False,
        "control_plane_http_status": http_status if isinstance(http_status, int) else None,
        "last_successful_poll_age_s": None,
        "error_code": None,
    }
    if http_status in (401, 403):
        result["error_code"] = "openai_poll_authentication_failed"
        return result
    if http_status == 429:
        result["error_code"] = "openai_poll_rate_limited"
        return result
    metrics = http.get(base_url + "/metrics")
    metrics.raise_for_status()
    last_success = 0.0
    for line in metrics.text.splitlines():
        name = line.split("{", 1)[0].split(" ", 1)[0]
        if name != "commands_poll_last_successful_timestamp_seconds":
            continue
        try:
            value = float(line.rsplit(" ", 1)[-1])
        except ValueError:
            continue
        if math.isfinite(value) and value > last_success:
            last_success = value
    age = time.time() - last_success
    if last_success > 0 and 0 <= age <= 90:
        result["control_plane_poll_verified"] = True
    if last_success > 0 and math.isfinite(age) and age >= 0:
        result["last_successful_poll_age_s"] = round(age, 1)
    result["ready"] = (
        startup_ready
        and result["control_plane_poll_verified"]
        and failures == 0
        and (http_status is None or http_status < 400)
    )
    return result


async def verify_local(url: str, token: str) -> dict[str, Any]:
    async with httpx2.AsyncClient(
        headers={"Authorization": "Bearer " + token}, trust_env=False
    ) as http:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            tools = await client.list_tools()
            names = {tool.name for tool in tools.tools}
            if names != EXPECTED_TOOLS or any(
                not tool.annotations
                or tool.annotations.read_only_hint is not True
                or tool.annotations.destructive_hint is not False
                for tool in tools.tools
            ):
                raise CoachError("Garmin MCP tool allowlist or read-only annotations failed.")
            result = await client.call_tool("get_data_quality_status")
            content = result.structured_content or {}
            if result.is_error or content.get("data", {}).get("status") != "ready":
                raise CoachError("Garmin local database is not ready.")
            return {
                "discovered_tools": sorted(names),
                "read_only_tools_verified": True,
                "database_ready": True,
            }


class OwnedProcesses:
    def __init__(self) -> None:
        self.processes: list[subprocess.Popen] = []
        self.job = None
        if sys.platform == "win32":
            import win32job

            self.job = win32job.CreateJobObject(None, "")
            info = win32job.QueryInformationJobObject(
                self.job, win32job.JobObjectExtendedLimitInformation
            )
            info["BasicLimitInformation"]["LimitFlags"] |= (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            win32job.SetInformationJobObject(
                self.job, win32job.JobObjectExtendedLimitInformation, info
            )

    def start(self, command: list[str], env: dict[str, str]) -> subprocess.Popen:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.processes.append(process)
        if self.job:
            import win32api
            import win32con
            import win32job

            handle = win32api.OpenProcess(
                win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, process.pid
            )
            try:
                win32job.AssignProcessToJobObject(self.job, handle)
            finally:
                win32api.CloseHandle(handle)
        return process

    def close(self) -> None:
        for process in reversed(self.processes):
            if process.poll() is None:
                process.terminate()
        for process in self.processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if self.job:
            self.job.Close()


def supervise(tunnel_id: str, runtime_key: str, data_dir: Path) -> None:
    validate_tunnel_id(tunnel_id)
    Database(data_dir / "coach.sqlite3").profile()  # Read only; never initializes/migrates.
    data_dir.mkdir(parents=True, exist_ok=True)
    status_path = data_dir / "chatgpt_tunnel_status.json"
    status: dict[str, Any] = {
        "tunnel_id": tunnel_id,
        "launcher_pid": os.getpid(),
        "chatgpt_call_verified": False,
    }

    def update(**fields: Any) -> None:
        status.update(fields, updated_at=now_iso())
        temporary = status_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(status, indent=2), encoding="utf-8")
        temporary.replace(status_path)

    owned = OwnedProcesses()
    token = secrets.token_urlsafe(32)
    mcp_port, health_port = free_port(), free_port()
    url = f"http://127.0.0.1:{mcp_port}/mcp"
    update(phase="local_starting", ready=False)
    try:
        worker = owned.start(
            [
                sys.executable,
                "-m",
                "garmin_ai_coach.transport",
                "--port",
                str(mcp_port),
                "--data-dir",
                str(data_dir),
            ],
            clean_environment() | {"GARMIN_MCP_LOCAL_BEARER": token, "OTEL_SDK_DISABLED": "true"},
        )
        with httpx.Client(trust_env=False, timeout=1) as http:
            deadline = time.monotonic() + 30
            while True:
                try:
                    if http.get(f"http://127.0.0.1:{mcp_port}/healthz").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                if worker.poll() is not None or time.monotonic() > deadline:
                    raise CoachError("Garmin local MCP gateway did not start.")
                time.sleep(0.2)
            if (
                http.post(url, json={}).status_code != 401
                or http.post(url, json={}, headers={"Authorization": "Bearer invalid"}).status_code
                != 401
            ):
                raise CoachError("Local unauthenticated request rejection failed.")
            verification = asyncio.run(verify_local(url, token))
            update(phase="local_verified", worker_pid=worker.pid, **verification)
            runtime = owned.start(
                tunnel_command(tunnel_id, mcp_port, health_port),
                clean_environment()
                | {
                    "CONTROL_PLANE_API_KEY": runtime_key,
                    "GARMIN_MCP_AUTHORIZATION": "Bearer " + token,
                },
            )
            health_url = f"http://127.0.0.1:{health_port}/readyz"
            admin_url = f"http://127.0.0.1:{health_port}"
            update(
                phase="tunnel_starting",
                tunnel_pid=runtime.pid,
                readiness_url=health_url,
                control_plane_poll_verified=False,
            )
            print(
                "Local MCP verified: ten read-only tools. Waiting for OpenAI tunnel readiness.",
                flush=True,
            )
            last_ready = False
            while True:
                if worker.poll() is not None or runtime.poll() is not None:
                    raise CoachError(
                        "Garmin MCP/tunnel exited. "
                        "Check runtime key permissions and network access."
                    )
                try:
                    connection = tunnel_health(http, admin_url)
                except (httpx.HTTPError, ValueError, AttributeError, TypeError):
                    connection = {
                        "ready": False,
                        "control_plane_poll_verified": False,
                        "error_code": "tunnel_health_unavailable",
                    }
                ready = connection["ready"]
                error_code = connection.get("error_code")
                if error_code == "openai_poll_authentication_failed":
                    update(phase="authentication_failed", **connection)
                    raise CoachError(
                        "OpenAI tunnel polling rejected "
                        f"(HTTP {connection['control_plane_http_status']}). "
                        "Enter a valid OpenAI runtime API key for the tunnel's organization; "
                        "the key and its principal need Tunnels Read + Use. "
                        "Do not use the Garmin API key."
                    )
                update(
                    phase="ready" if ready else "tunnel_not_ready",
                    **connection,
                )
                if ready != last_ready:
                    print(
                        "Garmin tunnel is connected to OpenAI and ready for ChatGPT discovery."
                        if ready
                        else "Garmin tunnel is temporarily not ready.",
                        flush=True,
                    )
                    last_ready = ready
                time.sleep(2)
    finally:
        owned.close()
        update(
            phase="authentication_failed"
            if status.get("phase") == "authentication_failed"
            else "stopped",
            ready=False,
            control_plane_poll_verified=False,
        )


def main() -> None:
    global CLIENT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tunnel-id")
    parser.add_argument("--tunnel-client", type=Path, default=CLIENT)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    try:
        if sys.platform != "win32":
            raise CoachError(
                "The optional tunnel supervisor currently requires Windows; "
                "use stdio or a separately managed gateway on other systems."
            )
        CLIENT = args.tunnel_client.expanduser().resolve()
        if not CLIENT.is_file():
            raise CoachError(
                "Install the tunnel client and set COACH_TUNNEL_CLIENT "
                "or --tunnel-client to its executable."
            )
        runtime_key = configured_runtime_key()
        if not runtime_key and not sys.stdin.isatty():
            raise CoachError(
                "Set COACH_OPENAI_TUNNEL_API_KEY in the local .env or run interactively."
            )
        if not args.tunnel_id and not sys.stdin.isatty():
            raise CoachError("Supply --tunnel-id when running without an interactive terminal.")
        tunnel_id = validate_tunnel_id(
            args.tunnel_id or input("Garmin tunnel ID (not a secret): ").strip()
        )
        args.data_dir.mkdir(parents=True, exist_ok=True)
        (args.data_dir / "chatgpt_tunnel_status.json").write_text(
            json.dumps(
                {
                    "phase": "awaiting_private_key",
                    "ready": False,
                    "tunnel_id": tunnel_id,
                    "launcher_pid": os.getpid(),
                    "updated_at": now_iso(),
                    "chatgpt_call_verified": False,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        warnings.simplefilter("error", getpass.GetPassWarning)
        if not runtime_key:
            runtime_key = getpass.getpass(
                "OpenAI runtime API key (hidden; Tunnels Read + Use): "
            ).strip()
        if not runtime_key:
            raise CoachError("A private runtime key is required.")
        if runtime_key.startswith("sk-admin-"):
            raise CoachError("Use a restricted runtime API key; never use an admin key here.")
        supervise(tunnel_id, runtime_key, args.data_dir.resolve())
    except KeyboardInterrupt:
        print("Stopped; Garmin MCP and tunnel children closed.")
    except CoachError as error:
        print(str(error))
        raise SystemExit(1) from None
    except Exception:
        raise SystemExit("Garmin tunnel setup failed; sensitive details withheld.") from None


if __name__ == "__main__":
    main()
