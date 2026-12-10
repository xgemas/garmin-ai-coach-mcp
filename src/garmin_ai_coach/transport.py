"""Authenticated loopback gateway for Secure MCP Tunnel; reads SQLite only."""

import argparse
import os
import secrets
from pathlib import Path
from typing import Any

import uvicorn
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .config import Settings
from .server import create_server


def reader_settings(data_dir: Path) -> Settings:
    # Never load .env or Garmin/OpenAI credentials in the MCP data-reader process.
    return Settings(
        _env_file=None,
        _env_prefix="GARMIN_READER_UNUSED_",
        data_dir=data_dir,
        garmin_enabled=False,
        garmin_personal_api_key=None,
        log_level="WARNING",
    )


class BearerGateway:
    def __init__(self, app: ASGIApp, token: str):
        if not token.isascii() or len(token) < 32:
            raise ValueError("A strong process-local bearer is required.")
        self.app = app
        self.authorization = ("Bearer " + token).encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["path"] == "/healthz":
            await JSONResponse({"status": "ok"})(scope, receive, send)
            return
        headers = [v for k, v in scope.get("headers", []) if k.lower() == b"authorization"]
        if len(headers) != 1 or not secrets.compare_digest(headers[0], self.authorization):
            await JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
            return
        await self.app(scope, receive, send)


def create_gateway(data_dir: Path, token: str) -> Any:
    server = create_server(reader_settings(data_dir))
    app = server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        max_request_body_size=1024 * 1024,
        host="127.0.0.1",
    )
    return BearerGateway(app, token)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        raise SystemExit("Invalid local port.")
    bearer = os.environ.pop("GARMIN_MCP_LOCAL_BEARER", "")
    for name in ("COACH_GARMIN_PERSONAL_API_KEY", "CONTROL_PLANE_API_KEY", "OPENAI_ADMIN_KEY"):
        os.environ.pop(name, None)
    try:
        app = create_gateway(args.data_dir, bearer)
    except Exception:
        raise SystemExit("Local MCP gateway configuration failed; details withheld.") from None
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="error", access_log=False)


if __name__ == "__main__":
    main()
