import json
from typing import Protocol

import redis

from app.core.config import get_settings


class SmsSender(Protocol):
    def send(self, phone: str, message: str) -> None: ...


class FakeSms:
    """Development inbox, shared by the web and job processes through Redis for ten minutes.

    Never logs messages: they contain OTPs.
    """

    KEY = "dev:sms"

    def __init__(self, url: str) -> None:
        self.client = redis.Redis.from_url(url, decode_responses=True)

    def send(self, phone: str, message: str) -> None:
        self.client.lpush(self.KEY, json.dumps({"phone": phone, "message": message}))
        self.client.ltrim(self.KEY, 0, 19)
        self.client.expire(self.KEY, 600)

    def inbox(self) -> list[dict[str, str]]:
        return [json.loads(item) for item in self.client.lrange(self.KEY, 0, -1)]


def get_sms() -> FakeSms:
    return FakeSms(get_settings().redis_url)
