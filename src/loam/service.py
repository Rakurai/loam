"""Contract 3. The process owns accepted work after the response."""

import asyncio
import json
import os
import tempfile
from collections.abc import AsyncIterator
from contextlib import aclosing
from functools import lru_cache
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from sse_starlette import EventSourceResponse, ServerSentEvent
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .adapter import Adapter, Object
from .client import DEFAULT_URL, Refused
from .diagnostics import fault
from .engine import Engine
from .feed import Feed
from .models import Project
from .reader import Reader, ReaderError
from .review import ReviewStore, error
from .storage import atomic, read_json, uid, write

app = FastAPI()
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
scratch = tempfile.TemporaryDirectory(prefix="loam-")
reviews = ReviewStore(Path(scratch.name))
config = Path(os.getenv("LOAM_HOME", str(Path.home() / ".loam"))) / "config.json"
settings = read_json(config) if config.exists() else {}
engine = Engine(settings)


@lru_cache
def load(name: str) -> Adapter:
    matches = list(entry_points(group="loam.adapters", name=name))
    if len(matches) != 1:
        raise error("adapter", f"Missing or ambiguous adapter {name}")
    adapter: Adapter = matches[0].load()()
    return adapter


@app.get("/status")
def status() -> Object:
    adapters = []
    for name in sorted({x.name for x in entry_points(group="loam.adapters")}):
        try:
            adapters.append({"name": name, "revision": load(name).describe()["revision"]})
        except Exception as exc:  # noqa: BLE001 - keep failures scoped to the adapter or operation
            adapters.append({"name": name, "error": fault("Adapter discovery", uid(), exc).message})
    return {"ready": True, "adapters": adapters}


_REQUIRED = {
    "describe": ("adapter",),
    "models": (),
    "limits": (),
    "configure": (),
    "create": ("project", "name", "adapter"),
    "update": ("project",),
    "activity": ("project",),
    "stop": ("project", "id"),
    "discard": ("project", "handle"),
    "equipment": ("project",),
    "prepare": ("project", "source"),
    "editable_copy": ("project", "change", "destination"),
    **{kind: ("project", "request") for kind in ("change", "execute", "observe")},
}


def envelope(call: str, body: Any) -> Object:
    if call not in _REQUIRED:
        raise error("request", "Unknown call")
    if not isinstance(body, dict):
        raise error("request", "Expected a JSON object")
    for field in _REQUIRED[call]:
        if field in ("request", "source"):
            if not isinstance(body.get(field), dict):
                raise error(field, "Expected an object")
        elif not isinstance(body.get(field), str) or not body[field].strip():
            raise error(field, "Expected nonempty text")
    for field in ("settings", "defaults", "models", "limits"):
        if body.get(field) is not None and not isinstance(body[field], dict):
            raise error(field, "Expected an object")
    if call == "prepare":
        source = body["source"]
        key = "submission_of" if "submission_of" in source else "path"
        if not isinstance(source.get(key), str) or not source[key]:
            raise error(f"source.{key}", "Expected nonempty text")
        if body.get("parent") is not None and not isinstance(body["parent"], str):
            raise error("parent", "Expected a change ID")
    return body


async def invoke(call: str, d: Object) -> object:
    if call == "describe":
        return load(d["adapter"]).describe()
    if call == "models":
        return engine.models()
    if call == "limits":
        return engine.limits()
    if call == "configure":
        engine.configure(d)
        atomic(config, settings)
        return {"models": engine.models(), "limits": engine.limits()}
    root = Path(d["project"])
    if not root.is_absolute():
        raise error("project", "Provide an absolute directory")
    root = root.resolve()
    if call in ("create", "update"):
        if call == "create":
            if (root / "project.json").exists():
                raise error("project", "Already a project")
            p = Project(name=d["name"], adapter=d["adapter"])
        else:
            p = Reader(root).project
        if d.get("settings") is not None:
            p.settings = d["settings"]
        if d.get("defaults") is not None:
            p.defaults = d["defaults"]
        issues = load(p.adapter).check_request(call, dict(d, settings=p.settings), p.settings)
        if not p.name.strip():
            issues.append({"field": "name", "message": "Provide a project name"})
        for key in ("count", "samples"):
            if key in p.defaults and (type(p.defaults[key]) is not int or p.defaults[key] < 1):
                issues.append(
                    {"field": f"defaults.{key}", "message": "Use a positive sample count"}
                )
        if issues:
            raise Refused(issues)
        write(root, p)
        return p
    reader = Reader(root, snapshot=True)
    if call == "activity":
        return engine.activity(root)
    if call == "stop":
        return engine.stop(root, d["id"])
    if call == "discard":
        return reviews.discard(root, d["handle"])
    p = reader.project
    a = load(p.adapter)
    if call == "equipment":
        return a.equipment(p.settings)
    if call == "prepare":
        parent = reader.change(d["parent"]) if d.get("parent") else None
        if parent and not reader.eligible_basis(parent.id):
            raise error("parent", "An ended change with an artifact is required")
        return await reviews.prepare(root, a, p.settings, d["source"], parent)
    if call == "editable_copy":
        return await reviews.editable_copy(
            root, a, p.settings, reader.change(d["change"]), Path(d["destination"]).resolve()
        )
    if call in {"change", "execute", "observe"}:
        return engine.submit(reader, a, call, d["request"], reviews)
    raise error("request", "Unknown call")


async def events(feed: Feed) -> AsyncIterator[ServerSentEvent]:
    async with aclosing(feed.messages()) as messages:
        async for message in messages:
            yield ServerSentEvent(event=message.type, data=message.model_dump_json())


@app.post("/activity/stream")
async def stream(request: Request) -> Response:
    return await post("activity/stream", request)


@app.post("/{call}")
async def post(call: str, request: Request) -> Response:
    origin = request.headers.get("origin")
    if origin and urlparse(origin).hostname not in {"localhost", "127.0.0.1", "::1"}:
        return JSONResponse({}, 403)
    try:
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeError):
            raise error("request", "Expected JSON") from None
        if call == "activity/stream":
            path = Path(envelope("activity", body)["project"])
            if not path.is_absolute():
                raise error("project", "Provide an absolute directory")
            reader = await asyncio.to_thread(Reader, path)
            return EventSourceResponse(events(engine.feeds[reader.root]), send_timeout=3, ping=10)
        return JSONResponse(jsonable_encoder(await invoke(call, envelope(call, body))))
    except Refused as exc:
        return JSONResponse({"errors": exc.errors}, 422)
    except ReaderError as exc:
        if exc.kind in ("unknown_id", "missing_file"):
            field = "project" if exc.kind == "missing_file" else "request"
            return JSONResponse({"errors": [{"field": field, "message": exc.reason}]}, 422)
        return JSONResponse({"error": fault("Project read", uid(), exc).message}, 500)
    except Exception as exc:  # noqa: BLE001 - sanitized HTTP error boundary
        return JSONResponse({"error": fault("Service call", uid(), exc).message}, 500)


def main() -> None:
    url = urlparse(os.getenv("LOAM_URL", DEFAULT_URL))
    uvicorn.run(
        app, host="127.0.0.1", port=url.port or 8771, access_log=False, timeout_graceful_shutdown=4
    )
