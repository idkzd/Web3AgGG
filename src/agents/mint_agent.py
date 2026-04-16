"""Auto-mint agent — автоматический фриминт с burner-кошелька.

Логика:
  1. Проверяем, что контракт — MINT-категория и риск не высокий
  2. Пробуем определить цену: mintPrice() / price() / cost() — должна быть 0
  3. Перебираем известные free-mint селекторы (publicMint, freeMint, mint(1), ...)
  4. Симулируем (eth_call) — если не reverts, отправляем реальную транзакцию
  5. Возвращаем результат для включения в Telegram-алерт
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Optional

import httpx

from src.config import Settings

log = logging.getLogger(__name__)

# ─── Известные free-mint function selectors ───────────────────────────────────
# (name, selector_hex, calldata)  — calldata для вызова
MINT_CANDIDATES = [
    ("freeMint()",          "a7ef4c62", ""),
    ("publicMint()",        "26092b83", ""),
    ("mint()",              "1249c58b", ""),
    # mint(uint256 qty=1)
    ("mint(uint256:1)",     "a0712d68", "0000000000000000000000000000000000000000000000000000000000000001"),
    # mintNFT(uint256 qty=1)
    ("mintNFT(uint256:1)",  "5a4fee30", "0000000000000000000000000000000000000000000000000000000000000001"),
    # claim()
    ("claim()",             "4e71d92d", ""),
]

# Функции для чтения цены минта (ожидаем 0)
PRICE_SELECTORS = [
    "26a4e8d2",  # mintPrice()
    "a035b1fe",  # price()
    "e8a3d485",  # cost()
    "d7e25b96",  # mintCost()
]


@dataclass
class MintResult:
    success: bool
    tx_hash: Optional[str] = None
    function_used: Optional[str] = None
    error: Optional[str] = None
    skipped: bool = False
    skip_reason: Optional[str] = None


class MintAgent:
    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def enabled(self) -> bool:
        return self.settings.AUTOMINT_ENABLED and bool(self.settings.BURNER_PRIVATE_KEY)

    async def try_mint(
        self,
        contract_address: str,
        risk_score: int,
        protocol_type: str,
    ) -> MintResult:
        """Пытается бесплатно заминтить контракт."""
        if not self.enabled:
            return MintResult(success=False, skipped=True, skip_reason="automint_disabled")

        if protocol_type not in ("MINT", "AIRDROP"):
            return MintResult(success=False, skipped=True, skip_reason=f"wrong_type:{protocol_type}")

        if risk_score > self.settings.AUTOMINT_MAX_RISK_SCORE:
            return MintResult(success=False, skipped=True, skip_reason=f"risk_too_high:{risk_score}")

        async with httpx.AsyncClient(timeout=20.0) as http:
            # 1. Проверяем gas price
            gas_ok = await self._check_gas(http)
            if not gas_ok:
                return MintResult(success=False, skipped=True, skip_reason="gas_too_high")

            # 2. Проверяем цену минта
            price_ok = await self._check_price(http, contract_address)
            if not price_ok:
                return MintResult(success=False, skipped=True, skip_reason="mint_not_free")

            # 3. Перебираем селекторы, симулируем и отправляем
            return await self._try_selectors(http, contract_address)

    async def _check_gas(self, http: httpx.AsyncClient) -> bool:
        """Проверяет текущий gas price."""
        try:
            result = await self._rpc(http, "eth_gasPrice", [])
            gwei = int(result, 16) / 1e9
            log.info("Current gas price: %.1f gwei (max: %.1f)", gwei, self.settings.AUTOMINT_MAX_GAS_GWEI)
            return gwei <= self.settings.AUTOMINT_MAX_GAS_GWEI
        except Exception as e:
            log.warning("Gas check failed: %s", e)
            return False

    async def _check_price(self, http: httpx.AsyncClient, address: str) -> bool:
        """Проверяет что цена минта = 0. Если функция не существует — считаем бесплатным."""
        for selector in PRICE_SELECTORS:
            try:
                result = await self._rpc(http, "eth_call", [
                    {"to": address, "data": "0x" + selector},
                    "latest",
                ])
                if result and result != "0x":
                    price_wei = int(result, 16)
                    if price_wei > 0:
                        log.info("Mint price for %s: %s wei (not free)", address, price_wei)
                        return False
                    log.info("Mint price for %s: 0 wei (free!)", address)
                    return True
            except Exception:
                continue
        # Ни одна price-функция не ответила — считаем что бесплатно
        log.info("No price function found for %s — assuming free", address)
        return True

    async def _try_selectors(self, http: httpx.AsyncClient, address: str) -> MintResult:
        """Перебирает селекторы: сначала симулирует, потом отправляет первый рабочий."""
        from eth_account import Account
        from eth_account.signers.local import LocalAccount

        account: LocalAccount = Account.from_key(self.settings.BURNER_PRIVATE_KEY)
        burner = account.address

        # Получаем nonce
        try:
            nonce_hex = await self._rpc(http, "eth_getTransactionCount", [burner, "pending"])
            nonce = int(nonce_hex, 16)
        except Exception as e:
            return MintResult(success=False, error=f"nonce_error:{e}")

        # Текущий gas
        try:
            gas_price_hex = await self._rpc(http, "eth_gasPrice", [])
            gas_price = int(gas_price_hex, 16)
        except Exception as e:
            return MintResult(success=False, error=f"gas_price_error:{e}")

        for fn_name, selector, calldata in MINT_CANDIDATES:
            data = "0x" + selector + calldata
            tx_params = {"to": address, "from": burner, "data": data, "value": "0x0"}

            # Симуляция
            try:
                sim = await self._rpc(http, "eth_call", [tx_params, "latest"])
                log.info("Simulation OK for %s via %s: %s", address, fn_name, sim)
            except Exception as e:
                log.debug("Simulation failed %s via %s: %s", address, fn_name, e)
                continue

            # Оцениваем gas
            try:
                gas_est_hex = await self._rpc(http, "eth_estimateGas", [tx_params])
                gas_limit = int(int(gas_est_hex, 16) * 1.2)  # +20% buffer
            except Exception:
                gas_limit = 200_000  # fallback

            # Строим и подписываем транзакцию
            chain_id = 1  # Ethereum mainnet
            tx = {
                "nonce": nonce,
                "to": address,
                "value": 0,
                "gas": gas_limit,
                "gasPrice": gas_price,
                "data": data,
                "chainId": chain_id,
            }
            signed = account.sign_transaction(tx)

            # Отправляем
            try:
                tx_hash_hex = await self._rpc(
                    http, "eth_sendRawTransaction",
                    [signed.raw_transaction.hex()],
                )
                log.info("✅ Auto-mint sent! %s via %s tx=%s", address, fn_name, tx_hash_hex)
                return MintResult(success=True, tx_hash=tx_hash_hex, function_used=fn_name)
            except Exception as e:
                log.warning("Send failed %s via %s: %s", address, fn_name, e)
                continue

        return MintResult(success=False, error="all_selectors_failed")

    async def _rpc(self, http: httpx.AsyncClient, method: str, params: list):
        resp = await http.post(
            self.settings.EVM_HTTP_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(data["error"].get("message", data["error"]))
        return data.get("result")
