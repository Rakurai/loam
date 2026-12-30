"""Expose installed plugin skills to the builder in SDK simple mode."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from claude_agent_sdk import SdkMcpTool, tool


def skill_tools(
    plugins: list[Path], on_skill: Callable[[str], None] | None = None
) -> list[SdkMcpTool[Any]]:
    skills: dict[str, str] = {}
    descriptions = []
    for plugin in plugins:
        for file in sorted((plugin / "skills").glob("*/SKILL.md")):
            front, _, body = file.read_text().removeprefix("---\n").partition("\n---\n")
            fields = {
                k: v.strip() for k, _, v in (line.partition(":") for line in front.splitlines())
            }
            name = fields.get("name", file.parent.name)
            if name == "new-workflow":
                continue
            descriptions.append(f"{name}: {fields.get('description', '')}")
            skills[name] = body.strip()
    if not skills:
        return []

    @tool(
        "load_skill",
        "Load one skill by name.\n" + "\n".join(descriptions),
        {
            "type": "object",
            "properties": {"name": {"type": "string", "enum": list(skills)}},
            "required": ["name"],
            "additionalProperties": False,
        },
    )
    async def load_skill(args: dict[str, Any]) -> dict[str, Any]:
        content = skills.get(args["name"])
        if content and on_skill:
            on_skill(args["name"])
        return {
            "is_error": content is None,
            "content": [{"type": "text", "text": content or "Choose a listed skill."}],
        }

    return [load_skill]
