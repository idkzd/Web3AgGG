"""Event Bus — Redis Streams based pub/sub."""
from __future__ import annotations

import logging
from typing import AsyncIterator, Callable, Awaitable

import orjson
import redis.asyncio as aioredis

from src.config import Settings
from src.models import RawDeploy

log = logging.getLogger(__name__)

STREAM_EVM = "deploys:evm"
STREAM_SOLANA = "deploys:solana"
GROUP_NAME = "tracker"


class EventBus:
    def __init__(self, settings: Settings):
        self.redis = aioredis.from_url(settings.REDIS_URL, decode_responses=False)

    async def publish(self, deploy: RawDeploy) -> None:
        stream = STREAM_SOLANA if deploy.chain == "solana" else STREAM_EVM
        await self.redis.xadd(stream, {"data": orjson.dumps(deploy.model_dump(mode="json"))})

    async def ensure_groups(self) -> None:
        for stream in (STREAM_EVM, STREAM_SOLANA):
            try:
                await self.redis.xgroup_create(stream, GROUP_NAME, id="0", mkstream=True)
            except aioredis.ResponseError:
                pass  # group already exists

    async def consume(self, consumer_name: str) -> AsyncIterator[RawDeploy]:
        """Читает из обоих стримов как consumer group."""
        streams = {STREAM_EVM: ">", STREAM_SOLANA: ">"}
        while True:
            entries = await self.redis.xreadgroup(
                GROUP_NAME, consumer_name, streams, count=10, block=1000,
            )
            for _stream, messages in entries:
                for msg_id, fields in messages:
                    raw = orjson.loads(fields[b"data"])
                    deploy = RawDeploy(**raw)
                    yield deploy
                    await self.redis.xack(_stream, GROUP_NAME, msg_id)
