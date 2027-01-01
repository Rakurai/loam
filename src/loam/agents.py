"""Claude Agent SDK implementation of Loam's agent facility (Contract 2, section 5).

One Facility serves one operation. It owns no queue, capacity, timeout or global
state: the caller bounds those and signals cancellation through ``stop``.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    EffortLevel,
    HookContext,
    HookInput,
    HookJSONOutput,
    HookMatcher,
    ResultError,
    ResultMessage,
    SystemMessage,
    ThinkingConfig,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from pydantic import TypeAdapter

from .adapter import AgentAssignment, Object
from .builder import BuilderHistory, BuilderPrompt
from .diagnostics import log as logger
from .media import inference_image, still_type, text_file
from .models import Change, Diagnostic, Record, Usage

_THINKING = TypeAdapter(ThinkingConfig)
_EFFORT = TypeAdapter(EffortLevel)


def _reasoning(role: str) -> tuple[ThinkingConfig | None, EffortLevel | None]:
    prefix = {"builder": "LOAM_BUILDER", "image-judge": "LOAM_JUDGE"}.get(role)
    if not prefix:
        return None, None
    thinking = os.getenv(f"{prefix}_THINKING")
    effort = os.getenv(f"{prefix}_EFFORT")
    return (
        _THINKING.validate_json(thinking, strict=True) if thinking else None,
        _EFFORT.validate_python(effort) if effort else None,
    )


@dataclasses.dataclass
class _Call:
    role: str
    key: str
    prompt: str
    system_prompt: str
    schema: Object
    allowed: list[Path]
    servers: Object
    images: list[tuple[str, Path]] = dataclasses.field(default_factory=list)
    cwd: Path | None = None
    builder: BuilderPrompt | None = None


@dataclasses.dataclass
class _Attempt:
    usage: Usage
    session: str | None = None
    outcome: Literal["completed", "stopped", "limit", "failed"] = "failed"
    started: bool = False
    responses: set[str] = dataclasses.field(default_factory=set)
    anonymous: int = 0

    @property
    def turns(self) -> int:
        """Model responses received, one per distinct message ID."""
        return len(self.responses) + self.anonymous

    def observe(self, msg: AssistantMessage) -> None:
        """Count a response once however many blocks or parallel calls it streamed."""
        if msg.model == "<synthetic>":
            return
        if msg.message_id:
            self.responses.add(msg.message_id)
        else:
            self.anonymous += 1  # Unknown grouping: overcount rather than grant allowance.


def _image_source(path: Path) -> Object:
    media_type = still_type(path)
    if not media_type:
        raise AgentInfrastructure("Only readable still images can be attached to inference.")
    try:
        content, media_type = inference_image(path.read_bytes(), media_type)
    except (OSError, ValueError) as exc:
        raise AgentInfrastructure(
            "Cannot read image for inference. Supply a readable still image such as PNG."
        ) from exc
    return {
        "type": "base64",
        "media_type": media_type,
        "data": base64.b64encode(content).decode("ascii"),
    }


async def _message(call: _Call) -> AsyncIterator[Object]:
    content: list[Object] = []
    for label, path in call.images:
        content.append({"type": "text", "text": label})
        content.append({"type": "image", "source": await asyncio.to_thread(_image_source, path)})
    content.append({"type": "text", "text": call.prompt})
    yield {
        "type": "user",
        "message": {"role": "user", "content": content},
        "parent_tool_use_id": None,
    }


class AgentError(Exception):
    """The commissioned work produced no usable result."""


class AgentOutputError(AgentError):
    """The agent finished without the required structured result."""


class AgentLimit(AgentError):
    """The aggregate turn allowance for a conversation is exhausted."""


class AgentInfrastructure(AgentError):
    """An external model or SDK process was unavailable."""


class AgentStopped(AgentError):
    """The stop signal ended the work."""


def _api_failure(result: ResultMessage | ResultError) -> str:
    """Translate SDK API failures without exposing provider text or request data."""
    if "Failed to load image or audio file" in (result.result or ""):
        return "Model service could not load media. Check the supplied files and formats."
    status = result.api_error_status
    return (
        f"Model service request failed (HTTP {status})"
        if status
        else "Model service request failed"
    )


class Facility:
    def __init__(
        self,
        root: Path,
        record: Record,
        model: str,
        limits: dict[str, Any],
        stop: asyncio.Event,
        notify: Callable[[str, str], None] | None = None,
    ) -> None:
        self.notify = notify
        self.root = Path(root)
        self.record = record
        self.model = model
        self.limits = limits
        self.stop = stop
        self._sessions: dict[str, str] = {}
        self._turns: dict[str, int] = {}
        self._dir = self.root / ".loam" / "agents"

    def report(self, kind: str, label: str) -> None:
        if self.notify:
            try:
                self.notify(kind, label)
            except Exception as exc:  # noqa: BLE001 - telemetry must not affect retries
                logger.warning("Agent activity unavailable: %s", type(exc).__name__)

    # -- public ------------------------------------------------------------

    async def commission(self, assignment: AgentAssignment) -> dict[str, Any]:
        prompt = assignment.instructions
        readable = []
        for path in assignment.files:
            if await asyncio.to_thread(text_file, path):
                readable.append(path)
            else:
                prompt += f"\nUnavailable for text inspection: {path.name}"
        if readable:
            prompt += "\nFiles to examine using Read:\n" + "\n".join(map(str, readable))
        servers: Object = {}
        for entry in assignment.tools:
            if entry.get("effect", "read") != "read":
                continue
            payload = entry.get("payload", entry)
            if "server" in payload:
                servers[entry["name"]] = payload["server"]
            elif "guidance" in payload:
                prompt += "\n" + payload["guidance"]
        call = _Call(
            assignment.role,
            f"{assignment.role}-{uuid.uuid4().hex[:8]}",
            prompt,
            assignment.system_prompt,
            assignment.result_schema,
            readable,
            servers,
            assignment.images,
        )
        return await self._attempt(call)

    async def build(
        self,
        change: Change,
        candidate: Path,
        controls: Object,
        equipment: list[Object],
        must_keep: Object,
        objections: list[Diagnostic],
        history: BuilderHistory,
        inspection: str | None = None,
    ) -> tuple[Object, str | None]:
        builder = await asyncio.to_thread(
            BuilderPrompt,
            self.root,
            change,
            candidate,
            controls,
            equipment,
            objections,
            must_keep,
            history,
            inspection,
        )
        # start_from is the only builder tool that can replace a file. A failed model
        # attempt cannot advance the next attempt's file or effective controls.
        original = builder.original
        initial_controls = deepcopy(controls)

        def restore() -> None:
            if original is None:
                candidate.unlink(missing_ok=True)
            else:
                candidate.write_bytes(original)
            controls.clear()
            controls.update(deepcopy(initial_controls))

        call = _Call(
            "builder",
            "builder",
            builder.prompt,
            builder.system_prompt,
            builder.schema,
            [candidate] if builder.large else [],
            builder.servers,
            images=builder.images,
            cwd=candidate.parent,
            builder=builder,
        )
        return await self._attempt(call, restore), builder.started_from

    async def _attempt(self, call: _Call, restore: Callable[[], None] | None = None) -> Object:
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        started = time.monotonic()
        usage = Usage(role=call.role, model=self.model)
        attempt = _Attempt(usage)
        warning = "Agent attempt ended without a result"
        try:
            async with asyncio.timeout(_seconds()):
                out = await self._once(call, attempt)
                attempt.outcome = "completed"
                return out
        except (AgentStopped, asyncio.CancelledError):
            attempt.outcome = "stopped"
            raise
        except AgentLimit:
            attempt.outcome = "limit"
            raise
        except (AgentError, TimeoutError, ClaudeSDKError, ConnectionError) as exc:
            if isinstance(exc, (AgentOutputError, AgentInfrastructure)):
                warning = str(exc)
            if isinstance(exc, ResultError):
                attempt.session = exc.session_id or attempt.session
                if isinstance(exc.data.get("usage"), dict):
                    _account(usage, exc.data["usage"])
            if self.stop.is_set():
                attempt.outcome = "stopped"
                raise AgentStopped("stopped") from exc
            if isinstance(exc, ResultError) and (
                exc.subtype == "error_max_turns" or exc.terminal_reason == "max_turns"
            ):
                attempt.outcome = "limit"
                raise AgentLimit("Agent turn allowance reached") from exc
            if isinstance(exc, ResultError) and exc.terminal_reason == "api_error":
                warning = _api_failure(exc)
                raise AgentInfrastructure(warning) from exc
            if isinstance(exc, AgentError):
                raise
            raise AgentInfrastructure("Agent service unavailable") from exc
        finally:
            cap = self.limits.get("agent_turns")
            spent = self._turns.get(call.key, 0) + attempt.turns
            if cap is not None and attempt.started and attempt.outcome == "limit":
                spent = max(spent, int(cap))  # The SDK counts more than Loam. Treat it as spent.
            self._turns[call.key] = spent
            usage.elapsed_ms = (time.monotonic() - started) * 1000
            self.record.usage.append(usage)
            facts = [f"{usage.elapsed_ms / 1000:.2f}s"]
            if usage.input_tokens is not None:
                facts.append(f"{usage.input_tokens} input tokens")
            if usage.output_tokens is not None:
                facts.append(f"{usage.output_tokens} output tokens")
            if attempt.outcome != "completed":
                self.report("warning", warning)
            self.report("usage", " · ".join(facts))
            if attempt.outcome != "completed" and restore:
                restore()
            self._index(call, attempt)

    async def _once(self, call: _Call, attempt: _Attempt) -> Object:
        key = call.key
        cap = self.limits.get("agent_turns")
        used = self._turns.get(key, 0)
        if cap is not None and used >= int(cap):
            raise AgentLimit(f"agent turn allowance of {cap} reached")
        attempt.started = True
        config = self._dir / "config"
        config.mkdir(exist_ok=True, mode=0o700)
        cwd = call.cwd or self._dir / "sessions" / self.record.id
        cwd.mkdir(exist_ok=True, parents=True)
        env = {
            "ANTHROPIC_BASE_URL": os.environ.get("ANTHROPIC_BASE_URL", "http://localhost:1337"),
            "ANTHROPIC_API_KEY": "local",
            "CLAUDE_CODE_USE_BEDROCK": "",
            "CLAUDE_CODE_SIMPLE": "" if call.builder else "1",
            "CLAUDE_CONFIG_DIR": str(config),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "ENABLE_TOOL_SEARCH": "false",
            "API_MAX_RETRIES": "0",
        }
        readable = {p.resolve() for p in call.allowed}
        builtins = ["Read"] if readable else []
        skills = call.builder.skills if call.builder else []
        if skills:
            builtins.append("Skill")

        async def permit(event: HookInput, _id: str | None, _ctx: HookContext) -> HookJSONOutput:
            if event["hook_event_name"] != "PreToolUse" or event["tool_name"] != "Read":
                return {}
            path = (cwd / str(event["tool_input"].get("file_path", ""))).resolve()
            allowed = path in readable and await asyncio.to_thread(text_file, path)
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "allow" if allowed else "deny",
                    "permissionDecisionReason": "Read only assigned text files.",
                }
            }

        thinking, effort = _reasoning(call.role)
        opts = ClaudeAgentOptions(
            thinking=thinking,
            effort=effort,
            tools=builtins,
            plugins=call.builder.plugins if call.builder else [],
            skills=skills,
            system_prompt=call.system_prompt or None,
            allowed_tools=[f"mcp__{n}__*" for n in call.servers],
            mcp_servers=call.servers,
            strict_mcp_config=True,
            hooks={"PreToolUse": [HookMatcher(matcher="^Read$", hooks=[permit])]}
            if readable
            else None,
            model=self.model,
            max_turns=None if cap is None else int(cap) - used,
            resume=self._sessions.get(key),
            cwd=cwd,
            settings=json.dumps({"cleanupPeriodDays": 36500}),
            env=env,
            output_format={"type": "json_schema", "schema": call.schema},
            setting_sources=[],
        )
        result: ResultMessage | None = None
        async with ClaudeSDKClient(opts) as client:
            await client.query(_message(call) if call.images else call.prompt)

            self.report("model_request", "Awaiting model response")
            tools: set[str] = set()
            known = {"StructuredOutput", *builtins}
            loading: dict[str, str] = {}
            prefixes = tuple(f"mcp__{server}__" for server in call.servers)

            async def watch() -> None:
                await self.stop.wait()
                await client.interrupt()

            watcher = asyncio.create_task(watch())
            try:
                async for msg in client.receive_response():
                    if isinstance(msg, SystemMessage) and msg.subtype == "init":
                        session = msg.data.get("session_id")
                        if isinstance(session, str):
                            attempt.session = session
                        # A configured MCP wildcard alone cannot authenticate a tool name.
                        advertised = msg.data.get("tools")
                        if isinstance(advertised, list):
                            known.update(
                                name
                                for name in advertised
                                if isinstance(name, str) and name.startswith(prefixes)
                            )
                    if isinstance(msg, AssistantMessage):
                        attempt.observe(msg)
                        for block in msg.content:
                            if isinstance(block, ToolUseBlock):
                                tools.add(block.id)
                                wanted = block.input.get("skill")
                                if block.name == "Skill" and wanted in skills:
                                    loading[block.id] = wanted
                                label = "Unavailable tool requested"
                                if block.name in known:
                                    name = block.name.rsplit("__", 1)[-1]
                                    if re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", name):
                                        label = f"Requested {name}"
                                self.report("tool", label)
                    if isinstance(msg, UserMessage) and isinstance(msg.content, list):
                        for block in msg.content:
                            if isinstance(block, ToolResultBlock) and block.tool_use_id in tools:
                                tools.remove(block.tool_use_id)
                                installed = loading.pop(block.tool_use_id, None)
                                if installed and not block.is_error:
                                    self.report("skill", f"Loaded {installed}")
                                if block.is_error:
                                    self.report("warning", "Tool returned an error")
                                if not tools:
                                    self.report("tool_result", "Awaiting agent response after tool")
                    if isinstance(msg, ResultMessage):
                        result = msg
                        attempt.session = result.session_id
                        _account(attempt.usage, result.usage or {})
            finally:
                watcher.cancel()
        if self.stop.is_set():
            raise AgentStopped("stopped")
        if result is None:
            raise AgentError("no result from agent")
        if result.subtype == "error_max_turns":
            raise AgentLimit(f"agent turn allowance of {cap} reached")
        if result.is_error and result.terminal_reason == "api_error":
            raise AgentInfrastructure(_api_failure(result))
        if result.is_error and result.subtype == "error_during_execution":
            raise AgentInfrastructure("Agent could not complete execution")
        if result.is_error:
            raise AgentError(f"agent failed: {result.subtype}")
        if not isinstance(result.structured_output, dict):
            raise AgentOutputError("Agent finished without the required StructuredOutput object")
        self._sessions[key] = result.session_id
        return dict(result.structured_output)

    def _index(self, call: _Call, attempt: _Attempt) -> None:
        """Link this attempt to the SDK transcript and retain its original briefing."""
        cap = self.limits.get("agent_turns")
        entry = {
            "started": attempt.started,
            "turns": attempt.turns,
            "remaining": None if cap is None else max(int(cap) - self._turns.get(call.key, 0), 0),
            "record": self.record.id,
            "attempt": len(self.record.usage),
            "role": call.role,
            "session": attempt.session,
            "model": attempt.usage.model,
            "at": datetime.now(UTC).isoformat(),
            "outcome": attempt.outcome,
            "prompt": call.prompt,
            "system_prompt": call.system_prompt,
            "images": [label for label, _ in call.images],
        }
        with (self._dir / "index.jsonl").open("a") as f:
            f.write(json.dumps(entry) + "\n")


def _account(usage: Usage, u: dict[str, Any]) -> None:
    # LM Studio includes cache hits in the input total.
    tokens = u.get("input_tokens")
    usage.input_tokens = tokens if isinstance(tokens, int) else None
    out = u.get("output_tokens")
    usage.output_tokens = out if isinstance(out, int) else None


def _seconds() -> float | None:
    try:
        v = float(os.environ.get("LOAM_LOCAL_SECONDS", ""))
    except ValueError:
        return None
    return v if v > 0 else None
