"""Validate and package only the private ChatGPT plugin's allowlisted assets."""

import argparse
import json
import re
import zipfile
from pathlib import Path

from defusedxml import ElementTree

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "chatgpt-plugin/garmin-ai-coach"
EXPECTED = {
    "plugin.json",
    ".codex-plugin/plugin.json",
    "mcp.json",
    ".mcp.json",
    "assets/coach-light.svg",
    "assets/coach-dark.svg",
    "skills/coaching/SKILL.md",
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tunnel-id", required=True, help="Your own dedicated tunnel ID")
    args = parser.parse_args()
    if not re.fullmatch(r"tunnel_[a-f0-9]{32}", args.tunnel_id):
        parser.error("Provide your own tunnel_ ID followed by 32 hexadecimal characters.")
    paths = {path.relative_to(SOURCE).as_posix() for path in SOURCE.rglob("*") if path.is_file()}
    if paths != EXPECTED or any(path.is_symlink() for path in SOURCE.rglob("*")):
        raise SystemExit("Unexpected plugin component or symbolic link.")
    manifest = json.loads((SOURCE / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["$schema"] == "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
    assert manifest["name"] == SOURCE.name
    assert manifest["extensions"]["com.openai"]["requires_local_executor"] is False
    legacy = json.loads((SOURCE / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    assert legacy["name"] == manifest["name"]
    assert legacy["version"] == manifest["version"]
    assert legacy["requires_local_executor"] is False
    assert legacy["interface"] == manifest["extensions"]["com.openai"]["interface"]
    interface = manifest["extensions"]["com.openai"]["interface"]
    assert len(interface["shortDescription"]) <= 30
    assert interface["category"] == "Data & Analytics"
    assert all(len(prompt) <= 128 for prompt in interface["defaultPrompt"])
    mcp = json.loads((SOURCE / "mcp.json").read_text(encoding="utf-8"))
    assert mcp["$schema"] == "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json"
    target = mcp["mcpServers"]["garmin-ai-coach"]
    assert target["type"] == "streamable-http" and "url" not in target
    options = target["extensions"]["com.openai"]
    assert options["tunnelId"] == "YOUR_GARMIN_TUNNEL_ID"
    assert options["auth"]["type"] == "none"
    compatibility_mcp = json.loads((SOURCE / ".mcp.json").read_text(encoding="utf-8"))
    compatibility_target = compatibility_mcp["mcpServers"]["garmin-ai-coach"]
    assert compatibility_target["extensions"] == target["extensions"]
    assert compatibility_target["type"] == target["type"]
    for name in ("coach-light.svg", "coach-dark.svg"):
        node = ElementTree.parse(SOURCE / "assets" / name).getroot()
        assert node.attrib["width"] == node.attrib["height"] == "128"
    output = ROOT / "dist/garmin-ai-coach-chatgpt.zip"
    output.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(EXPECTED):
            if name in {"mcp.json", ".mcp.json"}:
                config = json.loads((SOURCE / name).read_text(encoding="utf-8"))
                config["mcpServers"]["garmin-ai-coach"]["extensions"]["com.openai"]["tunnelId"] = (
                    args.tunnel_id
                )
                archive.writestr(name, json.dumps(config, indent=2) + "\n")
            else:
                archive.write(SOURCE / name, name)
    with zipfile.ZipFile(output) as archive:
        assert set(archive.namelist()) == EXPECTED
        assert archive.testzip() is None
    print("Validated private plugin archive: " + str(output))


if __name__ == "__main__":
    main()
