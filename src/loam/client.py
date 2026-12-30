"""Small, stateless loopback client."""

import os
from collections.abc import AsyncGenerator
from typing import Any, Literal, overload

import httpx
from pydantic import TypeAdapter

from .activity import Message

_message = TypeAdapter(Message)

type Object = dict[str, Any]

DEFAULT_URL = "http://127.0.0.1:8771"


class Refused(ValueError):
    def __init__(self, errors: list[dict[str, str]]):
        self.errors = errors
        super().__init__(", ".join(f"{e['field']}: {e['message']}" for e in errors))


class Client:
    def __init__(self, url: str | None = None):
        self.url = url or os.getenv("LOAM_URL", DEFAULT_URL)

    @overload
    async def call(self, call: Literal["activity", "equipment"], **args: Any) -> list[Object]: ...

    @overload
    async def call(
        self, call: Literal["change", "execute", "observe"], **args: Any
    ) -> dict[str, str]: ...

    @overload
    async def call(
        self,
        call: Literal[
            "status",
            "models",
            "limits",
            "configure",
            "create",
            "update",
            "describe",
            "prepare",
            "discard",
            "editable_copy",
            "stop",
        ],
        **args: Any,
    ) -> Object: ...

    @overload
    async def call(self, call: str, **args: Any) -> Object | list[Object]: ...

    async def call(self, call: str, **args: Any) -> Object | list[Object]:
        async with httpx.AsyncClient(base_url=self.url, trust_env=False, timeout=120) as http:
            r = (
                await http.get("/status")
                if call == "status"
                else await http.post("/" + call, json=args)
            )
            if r.status_code == 422:
                raise Refused(r.json()["errors"])
            r.raise_for_status()
            value: Object | list[Object] = r.json()
            return value

    async def status(self) -> Object:
        return await self.call("status")

    async def models(self) -> dict[str, str]:
        return await self.call("models")

    async def limits(self) -> Object:
        return await self.call("limits")

    async def configure(self, models: Object | None = None, limits: Object | None = None) -> Object:
        return await self.call("configure", models=models, limits=limits)

    async def create(
        self, project: str, name: str, adapter: str, settings: Object, defaults: Object
    ) -> Object:
        return await self.call(
            "create",
            project=project,
            name=name,
            adapter=adapter,
            settings=settings,
            defaults=defaults,
        )

    async def update(
        self, project: str, settings: Object | None = None, defaults: Object | None = None
    ) -> Object:
        return await self.call("update", project=project, settings=settings, defaults=defaults)

    async def describe(self, adapter: str) -> Object:
        return await self.call("describe", adapter=adapter)

    async def equipment(self, project: str) -> list[Object]:
        return await self.call("equipment", project=project)

    async def prepare(self, project: str, source: Object, parent: str | None = None) -> Object:
        return await self.call("prepare", project=project, source=source, parent=parent)

    async def discard(self, project: str, handle: str) -> Object:
        return await self.call("discard", project=project, handle=handle)

    async def editable_copy(self, project: str, change: str, destination: str) -> Object:
        return await self.call(
            "editable_copy", project=project, change=change, destination=destination
        )

    async def change(self, project: str, request: Object) -> dict[str, str]:
        return await self.call("change", project=project, request=request)

    async def execute(self, project: str, request: Object) -> dict[str, str]:
        return await self.call("execute", project=project, request=request)

    async def observe(self, project: str, request: Object) -> dict[str, str]:
        return await self.call("observe", project=project, request=request)

    async def stream(self, project: str) -> AsyncGenerator[Message]:
        """One connection. Reconnect explicitly and replace from the next snapshot."""
        async with (
            httpx.AsyncClient(base_url=self.url, trust_env=False, timeout=30) as http,
            http.stream("POST", "/activity/stream", json={"project": project}) as r,
        ):
            if r.status_code == 422:
                await r.aread()
                raise Refused(r.json()["errors"])
            r.raise_for_status()
            async for line in r.aiter_lines():
                if line.startswith("data:"):
                    yield _message.validate_json(line[5:])

    async def activity(self, project: str) -> list[Object]:
        return await self.call("activity", project=project)

    async def stop(self, project: str, id: str) -> dict[str, list[str]]:
        return await self.call("stop", project=project, id=id)
