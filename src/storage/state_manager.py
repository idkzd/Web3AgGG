"""Redis state manager — CRUD для ContractState."""
from __future__ import annotations

import orjson
import redis.asyncio as aioredis

from src.config import Settings
from src.models import ContractState, RawDeploy, FilterResult, AuditResult


class StateManager:
    def __init__(self, settings: Settings):
        self.redis = aioredis.from_url(settings.REDIS_URL, decode_responses=False)
        self.ttl = settings.BYTECODE_DEDUP_TTL

    def _key(self, chain: str, address: str) -> str:
        return f"contract:{chain}:{address}"

    async def init_state(self, deploy: RawDeploy) -> None:
        key = self._key(deploy.chain, deploy.address)
        state = ContractState(deploy=deploy, status="pending")
        await self.redis.set(key, orjson.dumps(state.model_dump(mode="json")), ex=self.ttl)

    async def get_state(self, chain: str, address: str) -> ContractState | None:
        key = self._key(chain, address)
        raw = await self.redis.get(key)
        if not raw:
            return None
        return ContractState(**orjson.loads(raw))

    async def update_status(self, chain: str, address: str, status: str) -> None:
        state = await self.get_state(chain, address)
        if state:
            state.status = status
            key = self._key(chain, address)
            await self.redis.set(key, orjson.dumps(state.model_dump(mode="json")), ex=self.ttl)

    async def save_filter_result(self, chain: str, address: str, result: FilterResult) -> None:
        state = await self.get_state(chain, address)
        if state:
            state.filter_result = result
            state.status = "filtered" if result.passed else "rejected"
            key = self._key(chain, address)
            await self.redis.set(key, orjson.dumps(state.model_dump(mode="json")), ex=self.ttl)

    async def save_audit_result(self, chain: str, address: str, result: AuditResult) -> None:
        state = await self.get_state(chain, address)
        if state:
            state.audit_result = result
            state.status = "done"
            key = self._key(chain, address)
            await self.redis.set(key, orjson.dumps(state.model_dump(mode="json")), ex=self.ttl)
            # Leaderboard
            await self.redis.zadd("risk:leaderboard", {f"{chain}:{address}": result.risk_score})

    async def get_top_risky(self, count: int = 20) -> list[tuple[str, float]]:
        return await self.redis.zrevrange("risk:leaderboard", 0, count - 1, withscores=True)
