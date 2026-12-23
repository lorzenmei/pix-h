"""Validate in-memory screenshot attachments before forwarding standard Pi images.

The Electron picker emits 8-bit, non-interlaced RGB/RGBA PNGs. Accept only that
profile, bound compressed and expanded data, and drop metadata before forwarding.
No image-library dependency, filesystem access, or external URLs.
"""
from __future__ import annotations

import base64
import struct
import zlib

MAX_PROMPT_IMAGES = 6
MAX_SCREENSHOT_BYTES = 15 * 1024 * 1024
MAX_SCREENSHOT_EDGE = 8192
_MAX_BASE64_LENGTH = 4 * ((MAX_SCREENSHOT_BYTES + 2) // 3)
_MAX_CHUNKS = 4096
_PNG = b"\x89PNG\r\n\x1a\n"


class PromptAttachmentError(ValueError):
    """The request did not contain bounded screenshot PNGs."""

    def __init__(self) -> None:
        super().__init__("Invalid screenshot attachment")


def _checked_png(raw: bytes) -> bytes:
    if not raw.startswith(_PNG):
        raise PromptAttachmentError()
    offset = len(_PNG)
    source = memoryview(raw)
    outgoing = [source[:offset]]
    compressed: list[memoryview] = []
    ended_idat = False
    row_size = expected = 0
    for i in range(_MAX_CHUNKS):
        if offset + 12 > len(raw):
            raise PromptAttachmentError()
        length, kind = struct.unpack_from("!I4s", raw, offset)
        end = offset + 8 + length
        if end + 4 > len(raw) or not kind.isalpha() or not kind[2:3].isupper():
            raise PromptAttachmentError()
        payload = source[offset + 8:end]
        crc = struct.unpack_from("!I", raw, end)[0]
        if zlib.crc32(payload, zlib.crc32(kind)) != crc:
            raise PromptAttachmentError()
        chunk = source[offset:end + 4]
        offset = end + 4
        if i == 0:
            if kind != b"IHDR" or length != 13:
                raise PromptAttachmentError()
            width, height, bits, color, compression, filter_method, interlace = struct.unpack("!IIBBBBB", payload)
            if (not 1 <= width <= MAX_SCREENSHOT_EDGE or not 1 <= height <= MAX_SCREENSHOT_EDGE or
                    bits != 8 or color not in (2, 6) or compression or filter_method or interlace):
                raise PromptAttachmentError()
            row_size = 1 + width * (3 if color == 2 else 4)
            expected = row_size * height
            outgoing.append(chunk)
        elif kind == b"IDAT":
            if ended_idat:
                raise PromptAttachmentError()
            compressed.append(payload)
            outgoing.append(chunk)
        elif kind == b"IEND":
            if length or offset != len(raw) or not compressed:
                raise PromptAttachmentError()
            outgoing.append(chunk)
            break
        elif kind[:1].isupper() or kind in (b"acTL", b"fcTL", b"fdAT"):
            raise PromptAttachmentError()  # Unexpected critical chunk or animation.
        else:
            # Discard ancillary content (e.g. compressed ICC/text data); do not
            # pass it to Pi or its providers. IDAT chunks must be contiguous.
            ended_idat = bool(compressed)
    else:
        raise PromptAttachmentError()

    decoder = zlib.decompressobj()
    try:
        scanlines = decoder.decompress(b"".join(compressed), expected + 1)
    except zlib.error as exc:
        raise PromptAttachmentError() from exc
    if (len(scanlines) != expected or not decoder.eof or decoder.unused_data or
            decoder.unconsumed_tail or any(f > 4 for f in scanlines[::row_size])):
        raise PromptAttachmentError()
    return raw if sum(map(len, outgoing)) == len(raw) else b"".join(outgoing)


def validate_prompt_images(value: object) -> list[dict[str, str]]:
    """Validate the entire list or raise; never forward a partial prompt."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_PROMPT_IMAGES:
        raise PromptAttachmentError()
    images = []
    for item in value:
        if (not isinstance(item, dict) or item.keys() != {"type", "mimeType", "data"} or
                item["type"] != "image" or item["mimeType"] != "image/png"):
            raise PromptAttachmentError()
        data = item["data"]
        if not isinstance(data, str) or not 1 <= len(data) <= _MAX_BASE64_LENGTH:
            raise PromptAttachmentError()
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError as exc:
            raise PromptAttachmentError() from exc
        if len(raw) > MAX_SCREENSHOT_BYTES:
            raise PromptAttachmentError()
        png = _checked_png(raw)
        images.append({"type": "image", "mimeType": "image/png", "data": base64.b64encode(png).decode("ascii")})
    return images
