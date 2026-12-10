"""Generate actual MCP responses from the isolated synthetic demo database."""

import asyncio
import json
from pathlib import Path

from mcp import Client

from garmin_ai_coach.config import Settings
from garmin_ai_coach.server import create_server

ROOT = Path(__file__).resolve().parents[1]


async def main() -> None:
    settings = Settings(_env_file=None, data_dir=ROOT / "data/demo")
    result = {"fixture": "SYNTHETIC ONLY", "as_of": "2026-11-28", "tools": {}}
    async with Client(create_server(settings)) as client:
        recent = await client.call_tool(
            "get_recent_activities", {"as_of": "2026-11-28", "limit": 3}
        )
        ident = recent.structured_content["data"][0]["id"]
        tools = await client.list_tools()
        for tool in tools.tools:
            args = {}
            if tool.name == "get_activity_details":
                args = {"activity_id": ident, "sample_limit": 3, "lap_limit": 3}
            elif tool.name not in {"get_athlete_profile", "get_data_quality_status"}:
                args = {"as_of": "2026-11-28"}
            if tool.name in {"get_cycling_analysis", "get_recent_activities"}:
                args["limit"] = 3
            response = await client.call_tool(tool.name, args)
            if response.is_error or "error" in response.structured_content:
                raise RuntimeError("Example generation failed: " + tool.name)
            result["tools"][tool.name] = {
                "arguments": args,
                "response": response.structured_content,
            }
    target = ROOT / "examples/mcp_responses.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print("Wrote ten synthetic MCP examples to examples/mcp_responses.json")


if __name__ == "__main__":
    asyncio.run(main())
