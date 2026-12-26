"""Private files: signed links and checks on uploaded photos."""

from datetime import datetime, timedelta
from urllib.parse import quote

from app.core.crypto import same, sign
from app.core.errors import AppError
from app.core.permissions import Actor

LINK_LIFE = timedelta(minutes=10)
MAX_PHOTO = 5 * 1024 * 1024
MAX_SIDE = 8000


def signed_url(actor: Actor, key: str, now: datetime) -> str:
    """Works for this person only, for ten minutes. Create it only after a permission check."""
    expires = int((now + LINK_LIFE).timestamp())
    signature = sign("file", f"{actor.user_id}:{expires}:{key}")
    return f"/files/{quote(key)}?expires={expires}&signature={signature}"


def check_signature(actor: Actor, key: str, expires: int, signature: str, now: datetime) -> None:
    expected = sign("file", f"{actor.user_id}:{expires}:{key}")
    if expires < now.timestamp() or not same(signature, expected):
        raise AppError("link_expired")


def clean_jpeg(content: bytes, max_side: int = MAX_SIDE) -> bytes:
    """Return the photo without its metadata, which can hold the place it was taken.

    Only JPEG is accepted; the page converts other formats before upload.
    """
    if len(content) > MAX_PHOTO:
        raise AppError("photo_too_big")
    if not content.startswith(b"\xff\xd8\xff"):
        raise AppError("photo_invalid")
    result, at, sized = bytearray(b"\xff\xd8"), 2, False
    while at + 4 <= len(content):
        if content[at] != 0xFF:
            break
        marker, length = content[at + 1], int.from_bytes(content[at + 2 : at + 4])
        if marker == 0xFF:  # padding
            at += 1
            continue
        end = at + 2 + length
        if length < 2 or end > len(content):
            break
        if marker == 0xDA:  # picture data follows
            stop = content.rfind(b"\xff\xd9")
            if not sized or stop < end:
                break
            return bytes(result + content[at : stop + 2])
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC) and length >= 8:
            height = int.from_bytes(content[at + 5 : at + 7])
            width = int.from_bytes(content[at + 7 : at + 9])
            if not (0 < height <= max_side and 0 < width <= max_side):
                break
            sized = True
        # Drop APP1-APP13, APP15 and comments; keep APP0 and APP14, which affect colour.
        if not (0xE1 <= marker <= 0xED or marker in (0xEF, 0xFE)):
            result += content[at:end]
        at = end
    raise AppError("photo_invalid")
