"""Small, stateless loopback client."""

import os
from typing import Any

import httpx

DEFAULT_URL = "http://127.0.0.1:8771"


class Refused(ValueError):
    def __init__(self, errors: list[dict[str, str]]):
        self.errors = errors
        super().__init__(", ".join(f"{e['field']}: {e['message']}" for e in errors))


class Client:
    def __init__(self, url: str | None = None):
        self.url = url or os.getenv("LOAM_URL", DEFAULT_URL)

    async def call(self, call: str, **args: Any) -> Any:
        async with httpx.AsyncClient(base_url=self.url, trust_env=False, timeout=120) as http:
            r = (
                await http.get("/status")
                if call == "status"
                else await http.post("/" + call, json=args)
            )
            if r.status_code == 422:
                raise Refused(r.json()["errors"])
            r.raise_for_status()
            return r.json()

    async def status(self) -> Any:
        return await self.call("status")

    async def models(self) -> Any:
        return await self.call("models")

    async def limits(self) -> Any:
        return await self.call("limits")

    async def configure(self, models: Any = None, limits: Any = None) -> Any:
        return await self.call("configure", models=models, limits=limits)

    async def create(
        self, project: Any, name: Any, adapter: Any, settings: Any, defaults: Any
    ) -> Any:
        return await self.call(
            "create",
            project=project,
            name=name,
            adapter=adapter,
            settings=settings,
            defaults=defaults,
        )

    async def update(self, project: Any, settings: Any = None, defaults: Any = None) -> Any:
        return await self.call("update", project=project, settings=settings, defaults=defaults)

    async def describe(self, adapter: Any) -> Any:
        return await self.call("describe", adapter=adapter)

    async def equipment(self, project: Any) -> Any:
        return await self.call("equipment", project=project)

    async def prepare(self, project: Any, source: Any, parent: Any = None) -> Any:
        return await self.call("prepare", project=project, source=source, parent=parent)

    async def discard(self, project: Any, handle: Any) -> Any:
        return await self.call("discard", project=project, handle=handle)

    async def editable_copy(self, project: Any, change: Any, destination: Any) -> Any:
        return await self.call(
            "editable_copy", project=project, change=change, destination=destination
        )

    async def change(self, project: Any, request: Any) -> Any:
        return await self.call("change", project=project, request=request)

    async def execute(self, project: Any, request: Any) -> Any:
        return await self.call("execute", project=project, request=request)

    async def observe(self, project: Any, request: Any) -> Any:
        return await self.call("observe", project=project, request=request)

    async def activity(self, project: Any) -> Any:
        return await self.call("activity", project=project)

    async def stop(self, project: Any, id: Any) -> Any:
        return await self.call("stop", project=project, id=id)
