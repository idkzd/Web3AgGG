"""Filter Layer — поиск DeFi-протоколов (стейкинг, минтинг, фарминг, NFT drops)."""
from __future__ import annotations

import hashlib
import logging

from src.config import Settings
from src.models import RawDeploy, FilterResult

log = logging.getLogger(__name__)

# ─── Сигнатуры DeFi-протоколов (4-byte selectors) ─────────────────────────

DEFI_SIGNATURES: dict[str, bytes] = {
    # === Staking / Farming ===
    "stake":              bytes.fromhex("a694fc3a"),  # stake(uint256)
    "unstake":            bytes.fromhex("2e17de78"),  # unstake(uint256)
    "getReward":          bytes.fromhex("3d18b912"),  # getReward()
    "earned":             bytes.fromhex("008cc262"),  # earned(address)
    "rewardPerToken":     bytes.fromhex("cd3daf9d"),  # rewardPerToken()
    "notifyReward":       bytes.fromhex("3c6b16ab"),  # notifyRewardAmount(uint256)
    "deposit_farm":       bytes.fromhex("e2bbb158"),  # deposit(uint256,uint256) — MasterChef
    "withdraw_farm":      bytes.fromhex("441a3e70"),  # withdraw(uint256,uint256)
    "pendingReward":      bytes.fromhex("1175a1dd"),  # pendingReward(uint256,address)

    # === Minting (NFT / public sale) ===
    "mint_nft":           bytes.fromhex("a0712d68"),  # mint(uint256)
    "mint_to":            bytes.fromhex("40c10f19"),  # mint(address,uint256)
    "publicMint":         bytes.fromhex("26092b83"),  # publicMint()
    "whitelistMint":      bytes.fromhex("7ba0e2e7"),  # whitelistMint(bytes32[])
    "setMerkleRoot":      bytes.fromhex("7cb64759"),  # setMerkleRoot(bytes32) — whitelist
    "tokenURI":           bytes.fromhex("c87b56dd"),  # tokenURI(uint256) — NFT

    # === Airdrop / Claim / Vesting ===
    "claim":              bytes.fromhex("4e71d92d"),  # claim()
    "claim_merkle":       bytes.fromhex("2e7ba6ef"),  # claim(uint256,address,uint256,bytes32[])
    "claimReward":        bytes.fromhex("b88a802f"),  # claimReward()
    "release":            bytes.fromhex("86d1a69f"),  # release()

    # === Launchpad / IDO / Presale ===
    "buyTokens":          bytes.fromhex("ec8ac4d8"),  # buyTokens(address)
    "contribute":         bytes.fromhex("d7bb99ba"),  # contribute()
    "finalize":           bytes.fromhex("4bb278f3"),  # finalize()

    # === Vault / Yield ===
    "deposit_vault":      bytes.fromhex("b6b55f25"),  # deposit(uint256) — ERC-4626
    "withdraw_vault":     bytes.fromhex("2e1a7d4d"),  # withdraw(uint256)
    "harvest":            bytes.fromhex("4641257d"),  # harvest()
    "compound":           bytes.fromhex("f69e2046"),  # compound()

    # === Lending / Borrow ===
    "supply":             bytes.fromhex("f2b9fdb8"),  # supply(...)
    "borrow":             bytes.fromhex("c5ebeaec"),  # borrow(uint256)
    "repay":              bytes.fromhex("0e752702"),  # repay(uint256)
    "liquidate":          bytes.fromhex("26c01303"),  # liquidationCall(...)
}

MIN_DEFI_MATCHES = 2        # минимум 2 совпадения
MIN_PROTOCOL_BYTECODE = 2000  # серьёзные протоколы > 2KB

KNOWN_INFRA: set[str] = {
    "0x5C69bEe701ef814a2B6a3EDD4B1652CB9cc5aA6f",
    "0x1F98431c8aD98523631AE4a59f267346ea31F984",
    "0x4e59b44847b379578588920cA78FbF26c0B4956C",
}


class DeployFilter:
    def __init__(self, settings: Settings, redis_client, w3=None):
        self.settings = settings
        self.redis = redis_client
        self.w3 = w3

    async def apply(self, deploy: RawDeploy) -> FilterResult:
        bytecode = bytes.fromhex(deploy.bytecode.removeprefix("0x")) if deploy.bytecode else b""
        bytecode_size = len(bytecode)

        # 1. Размер — мелкие стабы и прокси = мусор
        if bytecode_size < MIN_PROTOCOL_BYTECODE:
            return FilterResult(passed=False, reason="bytecode_too_small", bytecode_size=bytecode_size)

        # 2. Известная инфра
        if deploy.deployer.lower() in {f.lower() for f in KNOWN_INFRA}:
            return FilterResult(passed=False, reason="known_infra", bytecode_size=bytecode_size)

        # 3. Dedup
        bc_hash = hashlib.sha256(bytecode).hexdigest()
        is_dup = not await self.redis.sadd("bytecode:seen", bc_hash)
        if is_dup:
            return FilterResult(passed=False, reason="duplicate_bytecode", is_duplicate=True, bytecode_size=bytecode_size)
        await self.redis.expire("bytecode:seen", self.settings.BYTECODE_DEDUP_TTL)

        # 4. ★ Главный фильтр — DeFi сигнатуры
        matched_sigs = []
        for name, selector in DEFI_SIGNATURES.items():
            if selector in bytecode:
                matched_sigs.append(name)

        if len(matched_sigs) < MIN_DEFI_MATCHES:
            return FilterResult(passed=False, reason="no_defi_signatures", bytecode_size=bytecode_size)

        category = self._categorize(matched_sigs)

        # 5. On-chain проверки
        deployer_nonce = 0
        deployer_balance = 0
        if self.w3 and deploy.chain != "solana":
            try:
                from web3 import Web3
                checksum_addr = Web3.to_checksum_address(deploy.deployer)
                deployer_nonce = await self.w3.eth.get_transaction_count(checksum_addr)
                deployer_balance = await self.w3.eth.get_balance(checksum_addr)
            except Exception as e:
                log.warning("On-chain check failed for %s: %s", deploy.deployer, e)

        log.info(
            "Filter PASS [%s]: %s size=%d nonce=%d balance=%.4f ETH sigs=%s",
            category, deploy.address, bytecode_size, deployer_nonce,
            deployer_balance / 1e18, matched_sigs,
        )
        return FilterResult(
            passed=True,
            reason=f"defi_protocol:{category}|sigs:{','.join(matched_sigs)}",
            category=category,
            deployer_nonce=deployer_nonce,
            deployer_balance=deployer_balance,
            bytecode_size=bytecode_size,
        )

    @staticmethod
    def _categorize(sigs: list[str]) -> str:
        s = set(sigs)
        if s & {"stake", "unstake", "getReward", "earned", "notifyReward", "deposit_farm", "withdraw_farm", "pendingReward"}:
            return "STAKING"
        if s & {"mint_nft", "mint_to", "publicMint", "whitelistMint", "tokenURI", "setMerkleRoot"}:
            return "MINT"
        if s & {"claim", "claim_merkle", "claimReward", "release"}:
            return "AIRDROP"
        if s & {"buyTokens", "contribute", "finalize"}:
            return "LAUNCHPAD"
        if s & {"deposit_vault", "withdraw_vault", "harvest", "compound"}:
            return "VAULT"
        if s & {"supply", "borrow", "repay", "liquidate"}:
            return "LENDING"
        return "DEFI_OTHER"
