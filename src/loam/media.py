"""Prepare image bytes for local inference without modifying project files."""

from io import BytesIO

from PIL import Image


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
