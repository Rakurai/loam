"""Report failure sites without exposing arguments, local paths or exception text."""

import logging
import traceback
from pathlib import Path

from .models import Diagnostic

log = logging.getLogger("uvicorn.error.loam")


def fault(operation: str, identity: str, exc: BaseException) -> Diagnostic:
    frames = traceback.extract_tb(exc.__traceback__)
    location = " > ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames)
    cause = type(exc).__name__
    log.error("%s %s failed (%s) %s", operation, identity, cause, location)
    return Diagnostic(
        category="other", message=f"{operation} failed ({cause}), reference {identity}"
    )
