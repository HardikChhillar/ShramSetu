import hashlib
import hmac
import secrets

from app.core.config import get_settings


def new_token() -> str:
    return secrets.token_urlsafe(32)


def digest(token: str) -> str:
    """For random tokens: the database never holds a value that could be used to log in."""
    return hashlib.sha256(token.encode()).hexdigest()


def sign(purpose: str, value: str) -> str:
    """Keyed, so short values such as OTPs cannot be guessed from a copy of the database."""
    key = get_settings().secret_key.get_secret_value().encode()
    return hmac.new(key, f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())
