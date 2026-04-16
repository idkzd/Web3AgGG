"""Ingestion Layer — EVM contract deploy listener.

Strategy:
  - WebSocket  → subscribe to newHeads (tiny messages, no 1009 risk)
  - HTTP JSON-RPC → fetch full block + receipts (no WS size limit)
"""
from __future__ import annotations

import asyncio
import logging

import httpx
from web3 import AsyncWeb3
from web3.providers import WebSocketProvider

from src.config import Settings
from src.models import RawDeploy
from src.event_bus import EventBus

log = logging.getLogger(__name__)

MAX_HEX = 16_384        # 8 KB bytecode — достаточно для анализа сигнатур
BLOCK_CONCURRENCY = 3   # макс. параллельных обработок блоков


class EVMListener:
    """Слушает WS-подписку newHeads, данные блоков получает по HTTP."""

    def __init__(self, settings: Settings, bus: EventBus, chain: str = "eth"):
        self.settings = settings
        self.bus = bus
        self.chain = chain
        self._block_sem = asyncio.Semaphore(BLOCK_CONCURRENCY)

    async def run(self) -> None:
        log.info("EVM listener starting for chain=%s", self.chain)
        async with AsyncWeb3(WebSocketProvider(self.settings.EVM_WS_URL)) as w3:
            await self.run_with_w3(w3)

    async def run_with_w3(self, w3: AsyncWeb3) -> None:
        """Основной цикл — используется и самостоятельно, и из Pipeline."""
        async with httpx.AsyncClient(timeout=30.0) as http:
            await w3.eth.subscribe("newHeads")
            async for response in w3.socket.process_subscriptions():
                head = response["result"]
                block_num = head.get("number")
                if block_num is None:
                    continue
                # Обрабатываем в фоне, не блокируем приём новых head
                asyncio.create_task(self._process_block(http, block_num))

    async def _rpc(self, http: httpx.AsyncClient, method: str, params: list):
        """Один JSON-RPC вызов по HTTP."""
        resp = await http.post(
            self.settings.EVM_HTTP_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(data["error"])
        return data.get("result")

    async def _process_block(self, http: httpx.AsyncClient, block_num) -> None:
        async with self._block_sem:
            try:
                block = await self._rpc(http, "eth_getBlockByNumber", [hex(block_num), True])
            except Exception as e:
                log.warning("Failed to fetch block %s: %s", block_num, e)
                return

            if not block:
                return

            for tx in block.get("transactions", []):
                if tx.get("to") is not None:
                    continue  # не деплой
                await self._handle_deploy_tx(http, tx, block_num)

    async def _handle_deploy_tx(self, http: httpx.AsyncClient, tx: dict, block_num) -> None:
        tx_hash = tx.get("hash")
        try:
            receipt = await self._rpc(http, "eth_getTransactionReceipt", [tx_hash])
        except Exception as e:
            log.debug("Receipt error %s: %s", tx_hash, e)
            return

        if not receipt or not receipt.get("contractAddress"):
            return

        raw_input: str = tx.get("input", "0x") or "0x"
        bytecode = raw_input[:MAX_HEX] if len(raw_input) > MAX_HEX else raw_input

        deploy = RawDeploy(
            chain=self.chain,
            address=receipt["contractAddress"],
            deployer=tx["from"],
            tx_hash=tx_hash,
            bytecode=bytecode,
            block_number=int(block_num),
        )
        await self.bus.publish(deploy)
        log.info("EVM deploy detected: %s (bytecode %d chars)", deploy.address, len(bytecode))
