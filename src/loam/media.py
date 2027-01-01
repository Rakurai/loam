"""Prepare image bytes for local inference without modifying project files."""

from codecs import getincrementaldecoder
from io import BytesIO
from pathlib import Path

from PIL import Image


def still_type(path: Path) -> str | None:
    """Identify supported stills from the opened file before reading the body."""
    try:
        if path.is_file():
            with Image.open(path, formats=["JPEG", "PNG", "GIF", "WEBP"]) as image:
                if not getattr(image, "is_animated", False):
                    return image.get_format_mimetype()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        pass
    return None


def text_file(path: Path) -> bool:
    """Reject binary assignments before SDK Read or workflow text loading."""
    try:
        if not path.is_file():
            return False
        with path.open("rb") as stream:
            prefix = stream.read(4096)
        getincrementaldecoder("utf-8")().decode(prefix)
        return b"\0" not in prefix
    except (OSError, UnicodeError):
        return False


def workflow_bytes(path: Path) -> bytes:
    if not text_file(path):
        raise ValueError("Expected a readable text workflow")
    return path.read_bytes()


def inference_image(content: bytes, media_type: str) -> tuple[bytes, str]:
    """The local model endpoint accepts PNG but rejects WebP."""
    if media_type != "image/webp":
        return content, media_type
    try:
        with Image.open(BytesIO(content), formats=["WEBP"]) as image:
            if getattr(image, "is_animated", False):
                raise ValueError("Animated WebP requires a still image for inference.")
            output = BytesIO()
            image.save(output, format="PNG")
            return output.getvalue(), "image/png"
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Cannot decode WebP for inference. Check the image file.") from exc
