"""Data models."""
from __future__ import annotations

from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime


class RawDeploy(BaseModel):
    """Сырое событие деплоя контракта."""
    chain: str                    # eth, bsc, base, solana
    address: str
    deployer: str
    tx_hash: str
    bytecode: str                 # hex bytecode (EVM) или пустой (Solana)
    block_number: int
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class FilterResult(BaseModel):
    passed: bool
    reason: str = ""
    category: str = ""            # STAKING, MINT, AIRDROP, LAUNCHPAD, VAULT, LENDING
    deployer_nonce: int = 0
    deployer_balance: int = 0
    bytecode_size: int = 0
    is_duplicate: bool = False


class AuditResult(BaseModel):
    risk_score: int = Field(ge=0, le=100)
    verdict: str                  # SAFE | RISKY | SCAM
    protocol_type: str = ""       # STAKING | MINT | AIRDROP | LAUNCHPAD | VAULT | LENDING | OTHER
    opportunity: str = ""         # что можно сделать
    urgency: str = "LOW"          # HIGH | MEDIUM | LOW
    red_flags: list[str] = []
    green_flags: list[str] = []
    explanation: str = ""
    model: str = ""
    latency_ms: int = 0


class ContractState(BaseModel):
    """Полное состояние контракта в пайплайне."""
    deploy: RawDeploy
    filter_result: Optional[FilterResult] = None
    audit_result: Optional[AuditResult] = None
    liquidity_pool: Optional[str] = None
    liquidity_locked: Optional[bool] = None
    social_mentions: int = 0
    status: str = "pending"       # pending → filtering → analyzing → done | rejected
