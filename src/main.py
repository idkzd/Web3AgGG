"""Main pipeline — orchestrator."""
from __future__ import annotations

import asyncio
import logging
import signal
from datetime import datetime, timezone

import httpx

from src.config import Settings
from src.event_bus import EventBus
from src.listeners.evm_listener import EVMListener
from src.listeners.solana_listener import SolanaListener
from src.filters.deploy_filter import DeployFilter
from src.agents.audit_agent import AuditAgent
from src.agents.mint_agent import MintAgent
from src.storage.state_manager import StateManager
from src.models import RawDeploy

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)


class Pipeline:
    def __init__(self):
        self.settings = Settings()
        self.bus = EventBus(self.settings)
        self.state = StateManager(self.settings)
        self.filter = DeployFilter(self.settings, self.state.redis)  # w3 добавляется в run()
        self.agent = AuditAgent(self.settings)
        self.minter = MintAgent(self.settings)

    async def process(self, deploy: RawDeploy) -> None:
        """Полный пайплайн обработки одного деплоя."""
        await self.state.init_state(deploy)
        await self.state.update_status(deploy.chain, deploy.address, "filtering")

        # ── Filter ──
        filter_result = await self.filter.apply(deploy)
        await self.state.save_filter_result(deploy.chain, deploy.address, filter_result)

        if not filter_result.passed:
            log.info("REJECTED %s:%s reason=%s", deploy.chain, deploy.address, filter_result.reason)
            return

        # ── Analysis ──
        await self.state.update_status(deploy.chain, deploy.address, "analyzing")

        # Передаём первые 800 байт bytecode (hex = 1600 символов) — достаточно для
        # обнаружения паттернов mint/blacklist/honeypot, экономит ~60% токенов
        bytecode_preview = deploy.bytecode[:1600] if deploy.bytecode else ""
        source_code = (
            f"chain={deploy.chain} address={deploy.address} "
            f"deployer={deploy.deployer} bytecode_size={filter_result.bytecode_size}\n"
            f"bytecode_head={bytecode_preview}"
        )

        audit_result = await self.agent.audit(source_code, deploy.chain, deploy.address)
        await self.state.save_audit_result(deploy.chain, deploy.address, audit_result)

        log.info(
            "AUDITED %s:%s score=%d verdict=%s flags=%s",
            deploy.chain, deploy.address,
            audit_result.risk_score, audit_result.verdict, audit_result.red_flags,
        )

        # ── Alert ──
        await self._send_telegram(deploy, audit_result)

        # ── Auto-mint ──
        if self.minter.enabled and filter_result.category in ("MINT", "AIRDROP"):
            mint_result = await self.minter.try_mint(
                contract_address=deploy.address,
                risk_score=audit_result.risk_score,
                protocol_type=filter_result.category,
            )
            if mint_result.success:
                log.info("AUTO-MINT SUCCESS %s tx=%s", deploy.address, mint_result.tx_hash)
                await self._notify_mint(deploy.address, mint_result)
            elif not mint_result.skipped:
                log.warning("AUTO-MINT FAILED %s: %s", deploy.address, mint_result.error)

    def _build_buttons(self, deploy, audit_result) -> list:
        """Строит inline-клавиатуру для DeFi-протокола."""
        addr = deploy.address
        chain = deploy.chain

        etherscan = f"https://etherscan.io/address/{addr}" if chain == "eth" else f"https://bscscan.com/address/{addr}"
        dexscreener = f"https://dexscreener.com/{chain}/{addr}"
        debank = f"https://debank.com/contracts/{chain}/{addr}"

        rows = [
            [
                {"text": "� Explorer", "url": etherscan},
                {"text": "� DexScreener", "url": dexscreener},
            ],
            [
                {"text": "🏦 DeBank", "url": debank},
                {"text": "� Read Contract", "url": f"{etherscan}#readContract"},
            ],
        ]

        # Кнопка Write Contract — если SAFE, можно взаимодействовать
        if audit_result.risk_score < 50:
            rows.append([
                {"text": "✍️ Write Contract (interact)", "url": f"{etherscan}#writeContract"},
            ])

        return rows

    async def _send_telegram(self, deploy, audit_result) -> None:
        """Telegram алерт по новому DeFi-протоколу."""
        if not self.settings.TELEGRAM_BOT_TOKEN:
            return

        import httpx

        score = audit_result.risk_score
        verdict = audit_result.verdict
        ptype = audit_result.protocol_type
        urgency = audit_result.urgency

        # Иконки по типу протокола
        type_emoji = {
            "STAKING": "🥩", "MINT": "🎨", "AIRDROP": "🪂",
            "LAUNCHPAD": "🚀", "VAULT": "🏦", "LENDING": "🏧",
        }.get(ptype, "📦")

        # Иконка срочности
        urg_emoji = {"HIGH": "🔥🔥🔥", "MEDIUM": "🔥", "LOW": "⏳"}.get(urgency, "")

        if score >= 70:
            risk_bar = "�🔴🔴🔴🔴"
            header = f"🚨 *SCAM ALERT* — {score}/100"
        elif score >= 40:
            risk_bar = "🟡🟡🟡⚪⚪"
            header = f"⚠️ *{verdict}* — {score}/100"
        else:
            risk_bar = "🟢🟢🟢🟢🟢"
            header = f"✅ *{verdict}* — {score}/100"

        flags_line = ""
        if audit_result.red_flags:
            flags_line = f"\n🚩 Risks: `{'`, `'.join(audit_result.red_flags)}`"
        green_line = ""
        if audit_result.green_flags:
            green_line = f"\n💚 Pros: `{'`, `'.join(audit_result.green_flags)}`"

        text = (
            f"{header}\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"{type_emoji} *Type: {ptype}*  {urg_emoji}\n"
            f"Risk: {risk_bar}\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"🔗 Chain: `{deploy.chain.upper()}`\n"
            f"📄 Contract:\n`{deploy.address}`\n"
            f"👤 Deployer:\n`{deploy.deployer}`\n"
            f"📦 Block: `{deploy.block_number}`\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"💡 *Opportunity:*\n{audit_result.opportunity}"
            f"{flags_line}"
            f"{green_line}\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"_{audit_result.explanation}_"
        )

        keyboard = {"inline_keyboard": self._build_buttons(deploy, audit_result)}

        async with httpx.AsyncClient() as client:
            await client.post(
                f"https://api.telegram.org/bot{self.settings.TELEGRAM_BOT_TOKEN}/sendMessage",
                json={
                    "chat_id": self.settings.TELEGRAM_CHAT_ID,
                    "text": text,
                    "parse_mode": "Markdown",
                    "reply_markup": keyboard,
                    "disable_web_page_preview": True,
                },
            )

    async def _notify_mint(self, address: str, mint_result) -> None:
        """Уведомление об успешном авто-минте."""
        etherscan = f"https://etherscan.io/tx/{mint_result.tx_hash}"
        text = (
            f"🎨 <b>AUTO-MINT SUCCESS!</b>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"📄 Contract: <code>{address}</code>\n"
            f"⚙️ Function: <code>{mint_result.function_used}</code>\n"
            f"🔗 Tx: <a href='{etherscan}'>{mint_result.tx_hash[:20]}...</a>\n"
            f"━━━━━━━━━━━━━━━━━\n"
            f"<i>Бесплатный минт выполнен автоматически 🤖</i>"
        )
        await self._notify(text)

    async def _notify(self, text: str) -> None:
        """Отправляет служебное уведомление в Telegram (без кнопок)."""
        if not self.settings.TELEGRAM_BOT_TOKEN:
            return
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"https://api.telegram.org/bot{self.settings.TELEGRAM_BOT_TOKEN}/sendMessage",
                    json={
                        "chat_id": self.settings.TELEGRAM_CHAT_ID,
                        "text": text,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                    },
                )
                if resp.status_code != 200:
                    log.warning("Telegram notify %s: %s", resp.status_code, resp.text)
        except Exception as e:
            log.warning("Failed to send Telegram notify: %s", e)

    async def run(self) -> None:
        await self.bus.ensure_groups()

        started_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        await self._notify(
            "🟢 <b>DeFAI Tracker запущен</b>\n"
            "━━━━━━━━━━━━━━━━━\n"
            f"🕐 <code>{started_at}</code>\n"
            "🔗 Chains: <code>ETH</code> + <code>Solana</code>\n"
            f"🤖 Model: <code>{self.settings.DEEPSEEK_MODEL}</code>\n"
            "⚙️ Filters: bytecode, DeFi sigs, nonce, balance, dedup\n"
            "━━━━━━━━━━━━━━━━━\n"
            "<i>Мониторинг новых деплоев активен</i>"
        )
        log.info("Startup Telegram notify sent")

        evm = EVMListener(self.settings, self.bus, chain="eth")
        solana = SolanaListener(self.settings, self.bus)

        async def consumer():
            async for deploy in self.bus.consume("worker-1"):
                asyncio.create_task(self.process(deploy))

        # Запускаем EVM listener в отдельной задаче, получаем w3 через callback
        async def evm_with_filter():
            from web3 import AsyncWeb3
            from web3.providers import WebSocketProvider
            async with AsyncWeb3(WebSocketProvider(self.settings.EVM_WS_URL)) as w3:
                self.filter.w3 = w3  # передаём w3 в фильтр для on-chain проверок
                await evm.run_with_w3(w3)

        await asyncio.gather(
            evm_with_filter(),
            solana.run(),
            consumer(),
        )


def main():
    pipeline = Pipeline()

    async def _run():
        try:
            await pipeline.run()
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass
        except Exception as e:
            await pipeline._notify(
                f"💥 *Tracker CRASHED*\n"
                f"━━━━━━━━━━━━━━━━━\n"
                f"❌ Error: `{str(e)[:300]}`\n"
                f"_Требуется ручной перезапуск_"
            )
            raise
        finally:
            stopped_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            await pipeline._notify(
                f"🔴 *DeFAI Tracker остановлен*\n"
                f"━━━━━━━━━━━━━━━━━\n"
                f"🕐 `{stopped_at}`\n"
                f"_Мониторинг приостановлен_"
            )
            log.info("Shutdown Telegram notify sent")

    asyncio.run(_run())


if __name__ == "__main__":
    main()
