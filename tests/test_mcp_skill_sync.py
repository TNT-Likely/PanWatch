"""Verify public Agent Skill and MCP server.json stay synchronized with registered MCP tools."""

import json
from pathlib import Path
import re

from src.modules.administration.api import mcp as mcp_api


def test_public_skill_and_registry_manifest_stay_in_sync():
    root = Path(__file__).resolve().parents[1]
    skill_md = (root / "skills" / "panwatch" / "SKILL.md").read_text(encoding="utf-8")
    assert skill_md.startswith("---\n")
    assert "name: panwatch" in skill_md
    assert "/mcp-access" in skill_md
    assert (root / "skills" / "panwatch" / "references" / "workflows.md").is_file()

    tool_ref = (root / "skills" / "panwatch" / "references" / "tool-reference.md").read_text(encoding="utf-8")
    for tool_name in mcp_api._MCP_TOOLS:
        assert f"`{tool_name}`" in tool_ref, f"Missing tool `{tool_name}` in skill tool-reference.md"

    manifest = json.loads((root / "server.json").read_text(encoding="utf-8"))
    assert manifest["remotes"][0]["type"] == "streamable-http"
    assert any(h["name"] == "Authorization" and h["isSecret"] for h in manifest["remotes"][0]["headers"])
    assert re.match(r"^[0-9]+\.[0-9]+\.[0-9]+", manifest["version"])
