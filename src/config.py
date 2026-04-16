"""DeFAI Deploy Tracker — Config."""
from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    # ── RPC / WebSocket ──────────────────────────────
    EVM_WS_URL: str = "wss://eth-mainnet.g.alchemy.com/v2/YOUR_KEY"
    EVM_HTTP_URL: str = "https://eth-mainnet.g.alchemy.com/v2/YOUR_KEY"
    SOLANA_WS_URL: str = "wss://atlas-mainnet.helius-rpc.com?api-key=YOUR_KEY"
    SOLANA_HTTP_URL: str = "https://atlas-mainnet.helius-rpc.com/?api-key=YOUR_KEY"

    # ── LLM (OpenRouter) ────────────────────────────────
    DEEPSEEK_API_URL: str = "https://openrouter.ai/api/v1/chat/completions"
    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_MODEL: str = "deepseek/deepseek-v3.2"
    DEEPSEEK_MAX_CONCURRENT: int = 10

    # ── Redis ────────────────────────────────────────
    REDIS_URL: str = "redis://localhost:6379/0"

    # ── PostgreSQL ───────────────────────────────────
    PG_DSN: str = "postgresql+asyncpg://defai:defai@localhost:5432/defai"

    # ── Filters ──────────────────────────────────────
    MIN_BYTECODE_SIZE: int = 200
    MAX_DEPLOYER_NONCE: int = 1000
    MIN_DEPLOYER_BALANCE_WEI: int = 10_000_000_000_000_000  # 0.01 ETH
    BYTECODE_DEDUP_TTL: int = 86400

    # ── Alerts ───────────────────────────────────────
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHAT_ID: str = ""

    # ── Auto-mint (burner wallet) ─────────────────────
    BURNER_PRIVATE_KEY: str = ""          # приватный ключ burner-кошелька
    AUTOMINT_ENABLED: bool = True          # вкл/выкл авто-минт
    AUTOMINT_MAX_GAS_GWEI: float = 30.0    # не минтить если gas > N gwei
    AUTOMINT_MAX_RISK_SCORE: int = 40      # не минтить если риск выше

    class Config:
        env_file = ".env"
