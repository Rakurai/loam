"""Builder assignment: system prompt, message, tools and file access (builder prompt spec)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from .models import Change, Diagnostic
from .reader import Reader
from .skills import skill_tools
from .storage import read_json

LARGE = 24_000
SYSTEM_PROMPT = """\
You edit one working file to satisfy one instruction. Make only the changes it asks for.

Submit the whole change once, through StructuredOutput:
- ops: JSON Patch operations on the file.
- controls: only the control entries that change.
- summary: one clause saying what changed, such as "Raised steps from 20 to 30." \
If you could not do part of the instruction, say which part.

Your submission is applied and checked for you. If it comes back with defects, submit only the corrections.
Never write out the whole file. Write no other text."""
BUILDER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["summary"],
    "properties": {
        "ops": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["op", "path"],
                "properties": {
                    "op": {"enum": ["add", "replace", "remove", "move", "copy"]},
                    "path": {"type": "string"},
                    "from": {"type": "string"},
                    "value": {},
                },
            },
        },
        "controls": {
            "type": "object",
            "description": "Control entries to change, in the same shape as Controls",
        },
        "summary": {"type": "string"},
    },
}


class BuilderPrompt:
    def __init__(
        self,
        root: Path,
        change: Change,
        candidate: Path,
        controls: dict[str, Any],
        equipment: list[dict[str, Any]],
        objections: list[Diagnostic],
    ) -> None:
        self._root = Path(root)
        self._candidate = Path(candidate)
        self._controls = controls
        self._operator = dict(change.submission.controls)
        self._templates: dict[str, Path] = {}
        guidance: list[str] = []
        plugins: list[Path] = []
        new_workflow = ""
        servers: dict[str, Any] = {}
        for entry in equipment:
            fields = {
                **entry,
                **(entry["payload"] if isinstance(entry.get("payload"), dict) else {}),
            }
            effect = fields.get("effect")
            if effect == "edit":
                if isinstance(fields.get("guidance"), str):
                    guidance.append(fields["guidance"])
                if isinstance(fields.get("skill"), str):
                    plugins.append(Path(fields["skill"]))
                if isinstance(fields.get("templates"), dict):
                    self._templates.update({k: Path(v) for k, v in fields["templates"].items()})
                if isinstance(fields.get("new_workflow"), str):
                    new_workflow = fields["new_workflow"]
            elif effect == "read" and isinstance(fields.get("server"), dict):
                servers[str(fields["name"])] = fields["server"]

        is_new = not candidate.exists()
        self._references = {f"ref{i}": cid for i, cid in enumerate(change.references, 1)}
        names = [*(self._templates if is_new else ()), *self._references]
        tools = skill_tools(plugins)
        if names:
            tools.append(self._start_from_tool(names))
        if tools:
            servers["loam"] = create_sdk_mcp_server("loam", tools=tools)

        has_candidate = self._candidate.is_file() and self._candidate.stat().st_size > 0
        text = self._candidate.read_text() if has_candidate else ""
        text = _compact(text) if text else ""
        large = len(text) > LARGE
        self.servers: dict[str, Any] = servers
        self.allowed: list[Path] = [self._candidate] if large else []
        self.system_prompt: str = "\n\n".join([SYSTEM_PROMPT, *guidance])
        self.prompt: str = (
            _correction(objections)
            if objections
            else self._assignment(change, is_new, new_workflow, text, large)
        )

    def _assignment(
        self, change: Change, is_new: bool, new_workflow: str, text: str, large: bool
    ) -> str:
        sub = change.submission
        workflow = (
            f"{self._candidate.name}: read it with Read ({self._candidate.name})"
            if large
            else f"{self._candidate.name}: {text}"
            if text
            else ""
        )
        lines = [
            f"Task: {'new' if is_new else 'edit'}",
            f"Instruction: {sub.source.get('instruction', '')}",
            f"Context: {sub.context}",
            f"Images: {', '.join(sub.inputs)}",
            f"References: {', '.join(self._references)}",
            "",
            f"Controls: {json.dumps(self._controls, separators=(',', ':'))}"
            if self._controls
            else "",
            workflow,
        ]
        message = "\n".join(line for line in lines if line.strip() and not line.endswith(": "))
        return f"{new_workflow}\n\n{message}" if is_new and new_workflow else message

    def _start_from_tool(self, names: list[str]) -> Any:
        @tool(
            "start_from",
            "Copy a template or referenced change's workflow over the candidate and return it.",
            {
                "type": "object",
                "properties": {"name": {"type": "string", "enum": names}},
                "required": ["name"],
                "additionalProperties": False,
            },
        )
        async def start_from(args: dict[str, Any]) -> dict[str, Any]:
            name = args["name"]
            try:
                if name in self._references:
                    source = Reader(self._root).change(self._references[name])
                    if not source.artifact or not source.controls:
                        raise ValueError("no retained artifact")
                    text = (self._root / source.artifact).read_text()
                    effective = read_json(self._root / source.controls)
                    self._controls.clear()
                    self._controls.update({**effective, **self._operator})
                else:
                    text = self._templates[name].read_text()
                    self._controls.clear()
                    self._controls.update(self._operator)
            except (OSError, ValueError, TypeError, KeyError):
                return {
                    "is_error": True,
                    "content": [
                        {"type": "text", "text": f"Cannot start from {name}. Check the source."}
                    ],
                }
            self._candidate.write_text(text)
            return {"content": [{"type": "text", "text": _compact(text)}]}

        return start_from


def _compact(text: str) -> str:
    try:
        return json.dumps(json.loads(text), separators=(",", ":"))
    except ValueError:
        return text


def _correction(objections: list[Diagnostic]) -> str:
    head = (
        "Not applied:"
        if objections[0].details.get("not_applied")
        else "Applied, but the check found:"
    )
    lines = "\n".join(f"- {d.message}" for d in objections)
    return f"{head}\n{lines}\nSubmit only the corrections."
