"""Claude Agent SDK implementation of Loam's agent facility (Contract 2, section 5).

One Facility serves one operation. It owns no queue, capacity, timeout or global
state: the caller bounds those and signals cancellation through ``stop``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ClaudeSDKError,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultError,
    ResultMessage,
    create_sdk_mcp_server,
    tool,
)

from .adapter import AgentAssignment, Validation
from .models import Change, Diagnostic, Record, Usage
from .reader import Reader
from .storage import bindings

FILE_TOOLS = {
    "Read": "file_path",
    "Edit": "file_path",
    "Write": "file_path",
    "Glob": "path",
    "Grep": "path",
}
LOCAL_FAILURES = 2
BUILDER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
}


class AgentError(Exception):
    """The commissioned work produced no usable result."""


class AgentLimit(AgentError):
    """The aggregate turn allowance for a conversation is exhausted."""


class AgentInfrastructure(AgentError):
    """An external model or SDK process was unavailable."""


class InvalidControls(Exception):
    """A builder left an unreadable controls file."""


class AgentStopped(AgentError):
    """The stop signal ended the work."""


class Facility:
    def __init__(
        self, root: Path, record: Record, model: str, limits: dict[str, Any], stop: asyncio.Event
    ) -> None:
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

    # -- public ------------------------------------------------------------

    async def commission(self, assignment: AgentAssignment) -> dict[str, Any]:
        allowed = [Path(p) for p in assignment.files]
        servers, dirs, guidance = _equipment(assignment.tools, edit=False)
        prompt = assignment.instructions
        if allowed:
            prompt += "\nFiles to examine using Read:\n" + "\n".join(map(str, allowed))
        if guidance:
            prompt += "\n\n" + "\n\n".join(guidance)
        out = await self._run(
            key=f"{assignment.role}-{uuid.uuid4().hex[:8]}",
            role=assignment.role,
            prompt=prompt,
            schema=assignment.result_schema,
            allowed=allowed,
            writable=[],
            servers=servers,
            dirs=dirs,
        )
        return out

    async def build(
        self,
        change: Change,
        candidate: Path,
        controls: dict[str, Any],
        equipment: list[dict[str, Any]],
        validate: Callable[[], Awaitable[Validation]],
        objections: list[Diagnostic],
    ) -> str:
        candidate = Path(candidate)
        cfile = candidate.parent / f"{candidate.name}.controls.json"
        cfile.write_text(json.dumps(controls, indent=2, sort_keys=True))

        async def check(_: dict[str, Any]) -> dict[str, Any]:
            try:
                _reload(cfile, controls)
            except InvalidControls as exc:
                return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            v = await validate()
            return {"content": [{"type": "text", "text": _describe(v)}]}

        vtool = tool(
            "validate",
            "Validate the current candidate and controls files.",
            {"type": "object", "properties": {}},
        )(check)
        servers: dict[str, Any] = {"loam": create_sdk_mcp_server("loam", tools=[vtool])}
        extra, dirs, guidance = _equipment(equipment, edit=True)
        servers.update(extra)

        context_files = []
        reader = Reader(self.root)
        for cid in ([change.parent] if change.parent else []) + change.references:
            source = reader.change(cid)
            if source.artifact:
                context_files.append(self.root / source.artifact)
        for value in bindings(self.root, change.submission.inputs).values():
            context_files.extend(value if isinstance(value, list) else [value])
        key = "builder"
        if objections and key in self._sessions:
            prompt = (
                "Validation or execution found defects in the candidate. Correct them in the "
                "same files, keep controls consistent, then call validate and reply with a "
                "concise summary.\n\n"
                + "\n".join(
                    f"- [{d.category}] {d.message} {json.dumps(d.details)}" for d in objections
                )
            )
        else:
            sub = change.submission
            parts = [
                "Edit the working candidate to satisfy the instruction.",
                "Read-only parent, references and inputs: " + ", ".join(map(str, context_files))
                if context_files
                else "",
                f"Instruction:\n{sub.source.get('instruction', '')}",
                f"Context:\n{sub.context}" if sub.context else "",
                f"Candidate: {candidate}\nControls file (JSON, edit it as nodes change): {cfile}",
                f"Requested controls:\n{json.dumps(sub.controls, indent=2)}"
                if sub.controls
                else "",
                f"Current controls:\n{json.dumps(controls, indent=2)}",
                *guidance,
                (
                    "Use the validate tool on your files before finishing. "
                    "Return a concise summary of what you changed."
                ),
            ]
            prompt = "\n\n".join(p for p in parts if p)
        out = await self._run(
            key=key,
            role="builder",
            prompt=prompt,
            schema=BUILDER_SCHEMA,
            allowed=[candidate, cfile, *context_files],
            writable=[candidate, cfile],
            servers=servers,
            dirs=dirs,
        )
        _reload(cfile, controls)
        return str(out.get("summary", ""))

    # -- internals ---------------------------------------------------------

    async def _run(
        self,
        *,
        key: str,
        role: str,
        prompt: str,
        schema: dict[str, Any],
        allowed: list[Path],
        writable: list[Path],
        servers: dict[str, Any],
        dirs: list[Path],
    ) -> dict[str, Any]:
        return await self._attempts(key, prompt, schema, allowed, writable, servers, dirs, role)

    async def _attempts(
        self,
        key: str,
        prompt: str,
        schema: dict[str, Any],
        allowed: list[Path],
        writable: list[Path],
        servers: dict[str, Any],
        dirs: list[Path],
        role: str,
    ) -> dict[str, Any]:
        while True:
            started = time.monotonic()
            usage = Usage(role=role, model=self.model)
            local = self._is_local()
            try:
                if local and (secs := _seconds()):
                    async with asyncio.timeout(secs):
                        return await self._once(
                            key, prompt, schema, allowed, writable, servers, dirs, usage, local
                        )
                return await self._once(
                    key, prompt, schema, allowed, writable, servers, dirs, usage, local
                )
            except (AgentStopped, AgentLimit):
                raise
            except (AgentError, TimeoutError, ClaudeSDKError, ConnectionError) as exc:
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

    def _is_local(self) -> bool:
        return not self._fallback

    async def _once(
        self,
        key: str,
        prompt: str,
        schema: dict[str, Any],
        allowed: list[Path],
        writable: list[Path],
        servers: dict[str, Any],
        dirs: list[Path],
        usage: Usage,
        local: bool,
    ) -> dict[str, Any]:
        cap = self.limits.get("agent_turns")
        used = self._turns.get(key, 0)
        if cap is not None and used >= int(cap):
            raise AgentLimit(f"agent turn allowance of {cap} reached")
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        config = self._dir / "config"
        config.mkdir(exist_ok=True, mode=0o700)
        cwd = self._dir / "sessions" / self.record.id
        cwd.mkdir(exist_ok=True, parents=True)
        env: dict[str, str] = {}
        if self._fallback:
            env = {
                "CLAUDE_CODE_USE_BEDROCK": "1",
                "ANTHROPIC_BASE_URL": "",
                "CLAUDE_CODE_SIMPLE": "1",
                "ANTHROPIC_API_KEY": "",
            }
        elif local:
            env = {
                "CLAUDE_CODE_SIMPLE": "1",
                "ANTHROPIC_BASE_URL": os.environ.get("ANTHROPIC_BASE_URL", "http://localhost:1337"),
                "ANTHROPIC_API_KEY": "local",
                "CLAUDE_CODE_USE_BEDROCK": "",
            }
        env.update(
            CLAUDE_CONFIG_DIR=str(config),
            CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
            ENABLE_TOOL_SEARCH="false",
            API_MAX_RETRIES="0",
        )
        builtin = ["Read", "Glob", "Grep"] + (["Edit", "Write"] if writable else [])
        roots = [p.resolve() for p in allowed]
        write_roots = [p.resolve() for p in writable]

        async def permit(name: str, args: dict[str, Any], _ctx: Any) -> Any:
            if name in FILE_TOOLS:
                target = args.get(FILE_TOOLS[name])
                if target is None and name in ("Glob", "Grep"):
                    return PermissionResultDeny(message="Give an explicit path.")
                path = Path(str(target)).resolve()
                pool = write_roots if name in ("Edit", "Write") else roots
                if not any(path == r or r in path.parents for r in pool):
                    return PermissionResultDeny(message=f"{name} is not permitted on {path}.")
            return PermissionResultAllow()

        opts = ClaudeAgentOptions(
            tools=builtin,
            allowed_tools=[f"mcp__{n}__*" for n in servers],
            mcp_servers=servers,
            strict_mcp_config=True,
            can_use_tool=permit,
            model=self.model,
            max_turns=None if cap is None else int(cap) - used,
            resume=self._sessions.get(key),
            cwd=cwd,
            settings=json.dumps({"cleanupPeriodDays": 36500}),
            add_dirs=[*dirs],
            env=env,
            output_format={"type": "json_schema", "schema": schema},
            setting_sources=[],
        )
        log: list[Any] = [{"prompt": prompt}]
        result: ResultMessage | None = None
        async with ClaudeSDKClient(opts) as client:
            await client.query(prompt)

            async def watch() -> None:
                await self.stop.wait()
                await client.interrupt()

            watcher = asyncio.create_task(watch())
            try:
                async for msg in client.receive_response():
                    log.append(msg)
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
        self._sessions[key] = result.session_id
        self._turns[key] = used + (result.num_turns or 0)
        if result.subtype == "error_max_turns":
            raise AgentLimit(f"agent turn allowance of {cap} reached")
        if result.is_error and result.subtype == "error_during_execution":
            raise AgentInfrastructure("Agent could not complete execution")
        if result.is_error or not isinstance(result.structured_output, dict):
            raise AgentError(f"agent failed: {result.subtype}")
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


def _reload(cfile: Path, controls: dict[str, Any]) -> None:
    try:
        data = json.loads(cfile.read_text())
    except (OSError, ValueError) as exc:
        raise InvalidControls("Repair the controls file. Expected a readable JSON object.") from exc
    if not isinstance(data, dict):
        raise InvalidControls("Repair the controls file. Expected a JSON object.")
    controls.clear()
    controls.update(data)


def _describe(v: Validation) -> str:
    lines = [f"checked: {', '.join(v.checked) or 'none'}"]
    lines += [f"deferred: {d}" for d in v.deferred]
    lines += [f"[{d.category}] {d.message} {json.dumps(d.details)}" for d in v.diagnostics]
    if not v.diagnostics:
        lines.append("no defects found")
    return "\n".join(lines)


def _equipment(entries: list[Any], edit: bool) -> tuple[dict[str, Any], list[Path], list[str]]:
    """Split equipment into tool servers, skill directories and guidance text.

    Queueing entries are never exposed; editing entries only when ``edit``.
    """
    servers: dict[str, Any] = {}
    dirs: list[Path] = []
    guidance: list[str] = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        effect = e.get("effect", "read")
        if effect == "queue" or (effect == "edit" and not edit):
            continue
        payload = e.get("payload", e)
        name = str(e.get("name", f"tool{len(servers)}"))
        if isinstance(payload, dict) and "command" in payload:
            servers[name] = payload
        elif isinstance(payload, dict) and "server" in payload:
            servers[name] = payload["server"]
        elif isinstance(payload, dict) and "skill" in payload:
            dirs.append(Path(str(payload["skill"])))
        elif isinstance(payload, dict) and "guidance" in payload:
            guidance.append(f"{name}: {payload['guidance']}")
        elif isinstance(payload, str) and payload.strip():
            if "\n" not in payload and Path(payload).is_dir():
                dirs.append(Path(payload))
            else:
                guidance.append(f"{name}: {payload}")
    return servers, dirs, guidance
