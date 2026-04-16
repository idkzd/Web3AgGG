"""LLM Audit Agent — DeepSeek API integration."""
from __future__ import annotations

import asyncio
import logging
import time

import httpx
import orjson

from src.config import Settings
from src.models import AuditResult

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """Ты — ИИ-аналитик новых DeFi-протоколов. Тебе дают bytecode нового смарт-контракта. Твоя задача:

1. Определить ТИП протокола: STAKING, MINT/NFT, AIRDROP/CLAIM, LAUNCHPAD/IDO, VAULT/YIELD, LENDING или OTHER.
2. Оценить БЕЗОПАСНОСТЬ (risk_score 0-100, где 100 = гарантированный скам).
3. Определить ВОЗМОЖНОСТИ для пользователя: можно ли заминтить, застейкать, заклеймить, вложить средства.
4. Оценить СРОЧНОСТЬ: есть ли whitelist, лимит по времени, первых N участников.

Критерии риска:
- Owner может вывести все средства (rug pull)
- Нет timelock / multisig на админ-функции
- selfdestruct / delegatecall к неизвестным адресам
- Скрытые комиссии > 5%
- Нет возможности вывести средства (honeypot)
- Proxy без transparent upgrade

Критерии возможностей:
- Бесплатный минт (free mint)
- Стейкинг с наградами
- Airdrop / claim без условий
- Ранний доступ к IDO / presale
- Vault с yield > обычного

Формат ответа — строго JSON:
{"risk_score": <0-100>, "verdict": "SAFE|RISKY|SCAM", "protocol_type": "STAKING|MINT|AIRDROP|LAUNCHPAD|VAULT|LENDING|OTHER", "opportunity": "краткое описание что можно сделать с этим контрактом", "urgency": "HIGH|MEDIUM|LOW", "red_flags": ["список проблем"], "green_flags": ["список позитивных признаков"], "explanation": "2 предложения технический вывод"}

Отвечай ТОЛЬКО JSON. Никаких пояснений вне структуры."""


class AuditAgent:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._semaphore = asyncio.Semaphore(settings.DEEPSEEK_MAX_CONCURRENT)
        self._client = httpx.AsyncClient(
            timeout=60.0,
            headers={"Authorization": f"Bearer {settings.DEEPSEEK_API_KEY}"},
        )

    async def audit(self, source_code: str, chain: str, address: str) -> AuditResult:
        """Отправляет декомпилированный код на аудит в DeepSeek."""
        user_prompt = (
            f"Chain: {chain}\n"
            f"Contract: {address}\n\n"
            f"Decompiled source code:\n```\n{source_code[:12000]}\n```"
        )

        async with self._semaphore:
            t0 = time.monotonic()
            try:
                resp = await self._client.post(
                    self.settings.DEEPSEEK_API_URL,
                    json={
                        "model": self.settings.DEEPSEEK_MODEL,
                        "messages": [
                            {"role": "system", "content": SYSTEM_PROMPT},
                            {"role": "user", "content": user_prompt},
                        ],
                        "temperature": 0.1,
                        "max_tokens": 512,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"]

                # Парсим JSON из ответа LLM
                # Убираем возможные markdown-обертки
                content = content.strip()
                if content.startswith("```"):
                    content = content.split("\n", 1)[1].rsplit("```", 1)[0]

                parsed = orjson.loads(content)
                latency = int((time.monotonic() - t0) * 1000)

                return AuditResult(
                    risk_score=parsed["risk_score"],
                    verdict=parsed["verdict"],
                    protocol_type=parsed.get("protocol_type", "OTHER"),
                    opportunity=parsed.get("opportunity", ""),
                    urgency=parsed.get("urgency", "LOW"),
                    red_flags=parsed.get("red_flags", []),
                    green_flags=parsed.get("green_flags", []),
                    explanation=parsed.get("explanation", ""),
                    model=self.settings.DEEPSEEK_MODEL,
                    latency_ms=latency,
                )

            except Exception as e:
                log.error("DeepSeek audit failed for %s: %s", address, e)
                return AuditResult(
                    risk_score=50,
                    verdict="RISKY",
                    red_flags=["llm_audit_failed"],
                    explanation=f"LLM audit error: {e}",
                    model=self.settings.DEEPSEEK_MODEL,
                    latency_ms=int((time.monotonic() - t0) * 1000),
                )

    async def close(self) -> None:
        await self._client.aclose()
