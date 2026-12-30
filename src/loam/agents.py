"""Claude Agent SDK implementation of Loam's agent facility (Contract 2, section 5).

One Facility serves one operation. It owns no queue, capacity, timeout or global
state: the caller bounds those and signals cancellation through ``stop``.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import mimetypes
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    EffortLevel,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultError,
    ResultMessage,
    SdkPluginConfig,
    SystemMessage,
    ThinkingConfig,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
from pydantic import TypeAdapter

from .adapter import AgentAssignment, Object
from .builder import BuilderPrompt
from .diagnostics import log as logger
from .models import Change, Diagnostic, Record, Usage

LOCAL_FAILURES = 2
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
    builder: bool = False
    plugins: list[SdkPluginConfig] = dataclasses.field(default_factory=list)
    skills: list[str] = dataclasses.field(default_factory=list)


async def _message(call: _Call) -> AsyncIterator[Object]:
    content: list[Object] = []
    for label, path in call.images:
        media_type = mimetypes.guess_type(path.name)[0] or "image/png"
        content.extend(
            [
                {"type": "text", "text": label},
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": media_type,
                        "data": base64.b64encode(path.read_bytes()).decode("ascii"),
                    },
                },
            ]
        )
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
        self._model = model
        self.limits = limits
        self.stop = stop
        self._sessions: dict[str, str] = {}
        self._turns: dict[str, int] = {}
        self._local_failures = 0
        self._fallback = False
        self._dir = self.root / ".loam" / "agents"

    @property
    def model(self) -> str:
        return (
            (os.environ.get("LOAM_FALLBACK_MODEL") or self._model)
            if self._fallback
            else self._model
        )

    def report(self, kind: str, label: str) -> None:
        if self.notify:
            try:
                self.notify(kind, label)
            except Exception as exc:  # noqa: BLE001 - telemetry must not affect retries
                logger.warning("Agent activity unavailable: %s", type(exc).__name__)

    # -- public ------------------------------------------------------------

    async def commission(self, assignment: AgentAssignment) -> dict[str, Any]:
        prompt = assignment.instructions
        if assignment.files:
            prompt += "\nFiles to examine using Read:\n" + "\n".join(map(str, assignment.files))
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
            assignment.files,
            servers,
            assignment.images,
        )
        return await self._attempts(call)

    async def build(
        self,
        change: Change,
        candidate: Path,
        controls: Object,
        equipment: list[Object],
        must_keep: Object,
        objections: list[Diagnostic],
    ) -> Object:
        builder = BuilderPrompt(
            self.root,
            change,
            candidate,
            controls,
            equipment,
            objections,
            must_keep,
        )
        # start_from is the only builder tool that can replace a file. A failed model
        # attempt cannot advance the next attempt's file or effective controls.
        original = candidate.read_bytes() if candidate.is_file() else None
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
            [],
            builder.servers,
            images=builder.images,
            cwd=candidate.parent,
            builder=True,
            plugins=builder.plugins,
            skills=builder.skills,
        )
        return await self._attempts(call, restore)

    async def _attempts(self, call: _Call, restore: Callable[[], None] | None = None) -> Object:
        while True:
            started = time.monotonic()
            usage = Usage(role=call.role, model=self.model)
            local = not self._fallback
            succeeded = False
            warning = "Agent attempt ended without a result"
            try:
                async with asyncio.timeout(_seconds() if local else None):
                    out = await self._once(call, usage)
                    succeeded = True
                    return out
            except (AgentStopped, AgentLimit):
                raise
            except (AgentError, TimeoutError, ClaudeSDKError, ConnectionError) as exc:
                if isinstance(exc, AgentOutputError):
                    warning = str(exc)
                if isinstance(exc, ResultError) and isinstance(exc.data.get("usage"), dict):
                    _account(usage, exc.data["usage"], exc.data.get("total_cost_usd"))
                if self.stop.is_set():
                    raise AgentStopped("stopped") from exc
                if isinstance(exc, ResultError) and (
                    exc.subtype == "error_max_turns" or exc.terminal_reason == "max_turns"
                ):
                    raise AgentLimit("Agent turn allowance reached") from exc
                if not (local and os.environ.get("LOAM_FALLBACK_MODEL")):
                    if isinstance(exc, AgentError):
                        raise
                    raise AgentInfrastructure("Agent service unavailable") from exc
                self._local_failures += 1
                if self._local_failures >= LOCAL_FAILURES:
                    self._fallback = True
            finally:
                usage.elapsed_ms = (time.monotonic() - started) * 1000
                if local:
                    usage.cost_usd = None
                self.record.usage.append(usage)
                facts = [f"{usage.elapsed_ms / 1000:.2f}s"]
                if usage.input_tokens is not None:
                    facts.append(f"{usage.input_tokens} input tokens")
                if usage.output_tokens is not None:
                    facts.append(f"{usage.output_tokens} output tokens")
                if usage.cost_usd is not None:
                    facts.append(f"${usage.cost_usd:.4f}")
                if not succeeded:
                    self.report("warning", warning)
                self.report("usage", " · ".join(facts))
                if not succeeded and restore:
                    restore()

    async def _once(self, call: _Call, usage: Usage) -> Object:
        key = call.key
        cap = self.limits.get("agent_turns")
        used = self._turns.get(key, 0)
        if cap is not None and used >= int(cap):
            raise AgentLimit(f"agent turn allowance of {cap} reached")
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        config = self._dir / "config"
        config.mkdir(exist_ok=True, mode=0o700)
        cwd = call.cwd or self._dir / "sessions" / self.record.id
        cwd.mkdir(exist_ok=True, parents=True)
        env: dict[str, str] = {}
        if self._fallback:
            env = {
                "CLAUDE_CODE_USE_BEDROCK": "1",
                "ANTHROPIC_BASE_URL": "",
                "CLAUDE_CODE_SIMPLE": "1",
                "ANTHROPIC_API_KEY": "",
            }
        else:
            env = {
                "CLAUDE_CODE_SIMPLE": "1",
                "ANTHROPIC_BASE_URL": os.environ.get("ANTHROPIC_BASE_URL", "http://localhost:1337"),
                "ANTHROPIC_API_KEY": "local",
                "CLAUDE_CODE_USE_BEDROCK": "",
            }
        env.update(
            CLAUDE_CONFIG_DIR=str(config),
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
            ENABLE_TOOL_SEARCH="false",
            API_MAX_RETRIES="0",
        )
        # Commissioned work reads only its assigned files; the builder uses SDK defaults.
        readable = {p.resolve() for p in call.allowed}
        if call.builder:
            # Native skill discovery needs the full CLI, not simple mode.
            env["CLAUDE_CODE_SIMPLE"] = ""

        async def permit(name: str, args: Object, _ctx: Any) -> Any:
            if name == "Read" and (cwd / str(args.get("file_path", ""))).resolve() not in readable:
                return PermissionResultDeny(message="Read only the assigned file.")
            return PermissionResultAllow()

        thinking, effort = _reasoning(call.role)
        opts = ClaudeAgentOptions(
            thinking=thinking,
            effort=effort,
            tools=[
                *(["Read"] if readable or call.builder else []),
                *(["Skill"] if call.skills else []),
            ],
            plugins=call.plugins,
            skills=call.skills,
            system_prompt=call.system_prompt or None,
            allowed_tools=[f"mcp__{n}__*" for n in call.servers],
            mcp_servers=call.servers,
            strict_mcp_config=True,
            can_use_tool=None if call.builder else permit,
            model=self.model,
            max_turns=None if cap is None else int(cap) - used,
            resume=self._sessions.get(key),
            cwd=cwd,
            settings=json.dumps({"cleanupPeriodDays": 36500}),
            env=env,
            output_format={"type": "json_schema", "schema": call.schema},
            setting_sources=[],
        )
        log: list[Any] = [
            {
                "prompt": call.prompt,
                "system_prompt": call.system_prompt,
                "images": [label for label, _ in call.images],
            }
        ]
        result: ResultMessage | None = None
        async with ClaudeSDKClient(opts) as client:
            await client.query(_message(call) if call.images else call.prompt)

            self.report("model_request", "Awaiting model response")
            tools: set[str] = set()
            known = {"StructuredOutput"}
            if readable or call.builder:
                known.add("Read")
            if call.skills:
                known.add("Skill")
            loading: dict[str, str] = {}
            prefixes = tuple(f"mcp__{server}__" for server in call.servers)

            async def watch() -> None:
                await self.stop.wait()
                await client.interrupt()

            watcher = asyncio.create_task(watch())
            try:
                async for msg in client.receive_response():
                    log.append(msg)
                    if isinstance(msg, SystemMessage) and msg.subtype == "init":
                        # A configured MCP wildcard alone cannot authenticate a tool name.
                        advertised = msg.data.get("tools")
                        if isinstance(advertised, list):
                            known.update(
                                name
                                for name in advertised
                                if isinstance(name, str) and name.startswith(prefixes)
                            )
                    if isinstance(msg, AssistantMessage):
                        for block in msg.content:
                            if isinstance(block, ToolUseBlock):
                                tools.add(block.id)
                                wanted = block.input.get("skill")
                                if block.name == "Skill" and wanted in call.skills:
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
                        _account(usage, result.usage or {}, result.total_cost_usd)
            finally:
                watcher.cancel()
                self._save(key, usage, opts.resume, log, result)
        if self.stop.is_set():
            raise AgentStopped("stopped")
        if result is None:
            raise AgentError("no result from agent")
        self._turns[key] = used + (result.num_turns or 0)
        if result.subtype == "error_max_turns":
            raise AgentLimit(f"agent turn allowance of {cap} reached")
        if result.is_error and result.subtype == "error_during_execution":
            raise AgentInfrastructure("Agent could not complete execution")
        if result.is_error:
            raise AgentError(f"agent failed: {result.subtype}")
        if not isinstance(result.structured_output, dict):
            raise AgentOutputError("Agent finished without the required StructuredOutput object")
        self._sessions[key] = result.session_id
        return dict(result.structured_output)

    def _save(
        self,
        key: str,
        usage: Usage,
        resumed: str | None,
        log: list[Any],
        result: ResultMessage | None,
    ) -> None:
        session = result.session_id if result else (resumed or uuid.uuid4().hex)
        name = f"{self.record.id}-{session}.jsonl"
        with (self._dir / name).open("a") as f:
            for m in log:
                f.write(json.dumps(_plain(m), default=repr) + "\n")
        entry = {
            "record": self.record.id,
            "role": usage.role,
            "session": session,
            "model": self.model,
            "file": name,
            "at": datetime.now(UTC).isoformat(),
        }
        with (self._dir / "index.jsonl").open("a") as f:
            f.write(json.dumps(entry) + "\n")


# -- helpers -----------------------------------------------------------------


def _plain(obj: Any) -> Any:
    data = (
        dataclasses.asdict(obj)
        if dataclasses.is_dataclass(obj) and not isinstance(obj, type)
        else {"value": repr(obj)}
    )
    return {"type": type(obj).__name__, **data}


def _account(usage: Usage, u: dict[str, Any], cost: float | None) -> None:
    ins = [
        u.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    ]
    known = [i for i in ins if isinstance(i, int)]
    usage.input_tokens = sum(known) if known else None
    out = u.get("output_tokens")
    usage.output_tokens = out if isinstance(out, int) else None
    usage.cost_usd = cost


def _seconds() -> float | None:
    try:
        v = float(os.environ.get("LOAM_LOCAL_SECONDS", ""))
    except ValueError:
        return None
    return v if v > 0 else None
