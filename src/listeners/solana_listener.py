"""Ingestion Layer — Solana program deploy listener."""
from __future__ import annotations

import asyncio
import json
import logging

import websockets

from src.config import Settings
from src.models import RawDeploy
from src.event_bus import EventBus

log = logging.getLogger(__name__)

# BPF Loader Upgradeable program ID
BPF_LOADER = "BPFLoaderUpgradeab1e11111111111111111111111"


class SolanaListener:
    """Слушает Solana WS за транзакциями с BPFLoaderUpgradeable (deploy)."""

    def __init__(self, settings: Settings, bus: EventBus):
        self.settings = settings
        self.bus = bus

    async def run(self) -> None:
        log.info("Solana listener starting")
        while True:
            try:
                # Helius требует api-key в заголовке, а не в query для некоторых планов.
                # Пробуем стандартный публичный Solana mainnet как fallback.
                ws_url = self.settings.SOLANA_WS_URL
                extra_headers = {}
                if "helius-rpc.com" in ws_url and "api-key=" in ws_url:
                    # Helius: переносим ключ в заголовок
                    import urllib.parse
                    parsed = urllib.parse.urlparse(ws_url)
                    params = urllib.parse.parse_qs(parsed.query)
                    api_key = params.get("api-key", [""])[0]
                    ws_url = ws_url.split("?")[0]
                    extra_headers = {"Authorization": f"Bearer {api_key}"}

                async with websockets.connect(ws_url, extra_headers=extra_headers) as ws:
                    # Подписка на логи BPF Loader
                    subscribe_msg = json.dumps({
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "logsSubscribe",
                        "params": [
                            {"mentions": [BPF_LOADER]},
                            {"commitment": "confirmed"},
                        ],
                    })
                    await ws.send(subscribe_msg)
                    _ack = await ws.recv()  # subscription id

                    async for msg in ws:
                        data = json.loads(msg)
                        if "params" not in data:
                            continue
                        result = data["params"]["result"]
                        sig = result["value"]["signature"]
                        logs = result["value"]["logs"]

                        # Ищем инструкцию деплоя
                        if any("DeployWithMaxDataLen" in l or "InitializeBuffer" in l for l in logs):
                            deploy = await self._fetch_deploy_details(sig)
                            if deploy:
                                await self.bus.publish(deploy)
                                log.info("Solana deploy detected: %s", deploy.address)

            except Exception as e:
                log.error("Solana WS error: %s, reconnecting in 30s", e)
                await asyncio.sleep(30)

    async def _fetch_deploy_details(self, sig: str) -> RawDeploy | None:
        """Получает детали транзакции деплоя через HTTP RPC."""
        import httpx

        async with httpx.AsyncClient() as client:
            resp = await client.post(
                self.settings.SOLANA_HTTP_URL,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "getTransaction",
                    "params": [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}],
                },
            )
            tx = resp.json().get("result")
            if not tx:
                return None

            # Извлекаем program_id из инструкций
            instructions = tx["transaction"]["message"]["instructions"]
            for ix in instructions:
                if ix.get("programId") == BPF_LOADER:
                    parsed = ix.get("parsed", {})
                    if parsed.get("type") in ("deployWithMaxDataLen", "initializeBuffer"):
                        info = parsed.get("info", {})
                        return RawDeploy(
                            chain="solana",
                            address=info.get("programId", info.get("account", "")),
                            deployer=info.get("authority", info.get("payer", "")),
                            tx_hash=sig,
                            bytecode="",  # bytecode отдельно через getAccountInfo
                            block_number=tx.get("slot", 0),
                        )
        return None
