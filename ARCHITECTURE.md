# DeFAI Real-Time Deploy Tracker & AI Auditor

## Техническое задание v1.0

---

## 1. Общая архитектура

```
┌─────────────────────────────────────────────────────────────────┐
│                      INGESTION LAYER                            │
│                                                                 │
│  ┌──────────────┐  ┌──────────────┐  ┌───────────────────────┐ │
│  │ Solana WS    │  │ EVM WS       │  │ EVM Mempool           │ │
│  │ (geyser/rpc) │  │ (newHeads +  │  │ (txpool_content /     │ │
│  │              │  │  logs)       │  │  pending subscribe)   │ │
│  └──────┬───────┘  └──────┬───────┘  └──────────┬────────────┘ │
│         │                 │                      │              │
│         └────────────┬────┴──────────────────────┘              │
│                      ▼                                          │
│              ┌───────────────┐                                  │
│              │  Event Bus    │  (Redis Streams / asyncio Queue) │
│              └───────┬───────┘                                  │
└──────────────────────┼──────────────────────────────────────────┘
                       ▼
┌──────────────────────────────────────────────────────────────────┐
│                     FILTER LAYER                                 │
│                                                                  │
│  ┌─────────────────┐  ┌──────────────────┐  ┌────────────────┐  │
│  │ Bytecode Filter │  │ Deployer Scoring │  │ Liquidity Check│  │
│  │ (size, opcodes) │  │ (nonce, age, $)  │  │ (pool created?)│  │
│  └────────┬────────┘  └────────┬─────────┘  └───────┬────────┘  │
│           └─────────────┬──────┴─────────────────────┘           │
│                         ▼                                        │
│                  Pass / Reject                                   │
└─────────────────────┬────────────────────────────────────────────┘
                      ▼
┌──────────────────────────────────────────────────────────────────┐
│                    ANALYSIS LAYER                                 │
│                                                                   │
│  ┌───────────────┐  ┌────────────────────┐  ┌─────────────────┐  │
│  │ Decompiler    │  │ LLM Audit Agent    │  │ Social Scanner  │  │
│  │ (Panoramix /  │  │ (DeepSeek API)     │  │ (Twitter/TG)    │  │
│  │  Solana IDL)  │  │                    │  │                 │  │
│  └───────┬───────┘  └────────┬───────────┘  └───────┬─────────┘  │
│          └──────────────┬────┴───────────────────────┘            │
│                         ▼                                         │
│                ┌─────────────────┐                                │
│                │  Risk Scorer    │                                │
│                └────────┬────────┘                                │
└─────────────────────────┼────────────────────────────────────────┘
                          ▼
┌──────────────────────────────────────────────────────────────────┐
│                    STORAGE & OUTPUT                               │
│                                                                   │
│  ┌────────┐  ┌────────────┐  ┌──────────┐  ┌──────────────────┐ │
│  │ Redis  │  │ PostgreSQL │  │ Telegram │  │ REST/WS API     │  │
│  │ (hot)  │  │ (cold)     │  │ Bot      │  │ (dashboard)     │  │
│  └────────┘  └────────────┘  └──────────┘  └──────────────────┘  │
└──────────────────────────────────────────────────────────────────┘
```

---

## 2. Компоненты и ответственности

### 2.1 Ingestion Layer

| Сеть | Метод | Endpoint | Данные |
|------|-------|----------|--------|
| Solana | WebSocket `blockSubscribe` / Geyser gRPC | Helius / Triton | Транзакции с `SystemProgram.CreateAccount` или BPF Loader deploy |
| EVM (ETH/BSC/Base) | WebSocket `newPendingTransactions` + `eth_getTransactionReceipt` | Alchemy / QuickNode | tx с `to=null` (contract creation) |
| EVM Mempool | `txpool_content` polling / Bloxroute | Private node / Bloxroute | Pending contract creations до подтверждения |

**Критерий деплоя:**
- **EVM**: `tx.to == null` → contract creation, адрес = `CREATE`/`CREATE2`
- **Solana**: инструкция `BPFLoaderUpgradeab1e` → `DeployWithMaxDataLen` или `InitializeBuffer`

### 2.2 Filter Layer — Отсев мусора

Цель: сократить поток с ~1000 деплоев/час до ~50 релевантных.

| Фильтр | Логика | Порог отсечения |
|--------|--------|-----------------|
| **Bytecode Size** | `len(bytecode) < 200 bytes` → мусор (selfDestruct-стабы, minimal proxies) | < 200 B reject |
| **Known Factory** | Адрес деплоера в whitelist (Uniswap, OpenZeppelin, ...) → skip | exact match |
| **Deployer Nonce** | `nonce > 1000` → вероятно, фабрика спама | > 1000 reject |
| **Deployer Balance** | `balance < 0.01 ETH` → вероятно, throwaway wallet | < порог reject |
| **Duplicate Bytecode** | `keccak256(bytecode)` → Redis SET lookup | exact match reject |
| **Token Heuristic** | Наличие `Transfer(address,address,uint256)` event selector в bytecode → приоритет | boost score |
| **Liquidity Pair** | Через 30с проверить, создан ли пул на Uniswap/Raydium | нет пула → deprioritize |

### 2.3 Analysis Layer — AI Аудит

#### Декомпиляция
- **EVM**: `evmole` (extract selectors) → `panoramix` (decompile) → source code
- **Solana**: запрос IDL из Anchor registry, если нет → `solana-decompiler` (частичный)
- **Fallback**: raw bytecode + selector signatures из 4byte.directory

#### LLM Agent (DeepSeek)
- Вход: decompiled source / ABI + bytecode patterns
- Системный промпт: жёсткий аудит-шаблон (см. секцию 5)
- Выход: JSON `{risk_score, verdict, red_flags, explanation}`
- Rate limit: макс 10 req/s, queue через `asyncio.Semaphore`

#### Social Scanner
- Twitter API v2 → поиск по адресу контракта / имени токена
- Telegram: Playwright headless → парсинг каналов (список заранее)
- Результат: `{mentions_count, sentiment, linked_website}`

---

## 3. Стек технологий

### 3.1 Core

```
Python 3.12+
├── asyncio          — event loop для всех WebSocket подключений
├── aiohttp          — HTTP клиент для RPC batch-запросов
├── websockets       — WS клиент для подписок
├── web3.py (v7+)    — EVM взаимодействие
├── solders           — Solana примитивы (быстрый Rust-binding)
├── solana-py         — Solana RPC клиент
├── anchorpy          — парсинг IDL / Anchor программ
├── evmole            — извлечение selectors из bytecode
├── redis[asyncio]    — async Redis клиент (aioredis)
├── sqlalchemy[asyncio] — PostgreSQL ORM
├── httpx             — HTTP/2 клиент для DeepSeek API
├── orjson            — быстрый JSON парсер
├── pydantic v2       — валидация данных
├── playwright        — headless browser для парсинга соцсетей
├── apscheduler       — переодические задачи (ликвидность, ре-скан)
└── structlog         — структурированное логирование
```

### 3.2 Infra

```
Docker + docker-compose
├── Redis 7 (Streams + кэш)
├── PostgreSQL 16 (архивное хранилище)
├── Grafana + Prometheus (мониторинг)
└── Nginx (reverse proxy для API)
```

### 3.3 Опционально (Rust-компоненты для скорости)

```
rust
├── yellowstone-grpc   — Geyser gRPC клиент (Solana)
├── ethers-rs          — EVM RPC (альтернатива web3.py)
├── pyo3               — Python-биндинги для hot-path
└── tokio              — async runtime
```

---

## 4. Структура БД

### 4.1 Redis (горячее хранилище, TTL = 24h)

```
# ── Streams (event bus) ──────────────────────────────
XADD deploys:evm * chain "eth" tx_hash "0x..." deployer "0x..." bytecode_hash "0x..."
XADD deploys:solana * tx_sig "..." program_id "..." deployer "..."

# ── Hash (состояние контракта) ────────────────────────
HSET contract:{chain}:{address}
  status          "pending|filtering|analyzing|done"
  deployer        "0x..."
  deploy_tx       "0x..."
  bytecode_hash   "0x..."
  bytecode_size   "4523"
  block_number    "19234567"
  timestamp       "1713264000"
  filter_passed   "1"
  risk_score      "75"
  verdict         "RISKY"
  red_flags       '["owner_mint","high_tax"]'
  llm_response    '{...full json...}'
  liquidity_pool  "0x...pair_address"
  liquidity_locked "false"
  social_mentions "3"

EXPIRE contract:{chain}:{address} 86400

# ── Set (дедупликация bytecode) ───────────────────────
SADD bytecode:seen "0xKECCAK..."

# ── Sorted Set (лидерборд по риску) ───────────────────
ZADD risk:leaderboard {risk_score} "{chain}:{address}"

# ── Rate limiting ─────────────────────────────────────
SET ratelimit:deepseek:window {count} EX 60
```

### 4.2 PostgreSQL (холодное хранилище)

```sql
CREATE TABLE contracts (
    id              BIGSERIAL PRIMARY KEY,
    chain           VARCHAR(16) NOT NULL,        -- eth, bsc, base, solana
    address         VARCHAR(66) NOT NULL UNIQUE,
    deployer        VARCHAR(66) NOT NULL,
    deploy_tx       VARCHAR(130) NOT NULL,
    bytecode_hash   VARCHAR(66) NOT NULL,
    bytecode_size   INT NOT NULL,
    block_number    BIGINT NOT NULL,
    deployed_at     TIMESTAMPTZ NOT NULL,
    discovered_at   TIMESTAMPTZ DEFAULT now(),

    -- Filter results
    filter_passed   BOOLEAN NOT NULL DEFAULT false,
    filter_reason   TEXT,

    -- AI Audit
    risk_score      SMALLINT,                    -- 0-100
    verdict         VARCHAR(8),                  -- SAFE, RISKY, SCAM
    red_flags       JSONB DEFAULT '[]',
    llm_explanation TEXT,
    llm_model       VARCHAR(64),
    llm_latency_ms  INT,

    -- Liquidity
    liquidity_pool  VARCHAR(66),
    liquidity_locked BOOLEAN,
    liquidity_amount NUMERIC(30,18),

    -- Social
    social_mentions INT DEFAULT 0,
    social_sentiment FLOAT,

    -- Indexes
    created_at      TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX idx_contracts_chain_deployed ON contracts(chain, deployed_at DESC);
CREATE INDEX idx_contracts_risk ON contracts(risk_score DESC) WHERE risk_score IS NOT NULL;
CREATE INDEX idx_contracts_deployer ON contracts(deployer);
CREATE INDEX idx_contracts_bytecode ON contracts(bytecode_hash);
```

---

## 5. Системный промпт для LLM-агента

```json
{
  "role": "system",
  "content": "Ты — специализированный ИИ-аудитор смарт-контрактов. Твоя единственная цель: выявить признаки мошенничества (scam, rugpull, honeypot) в предоставленном коде.\n\nКритерии анализа:\n1. Наличие функций Mint, которые может вызвать владелец.\n2. Скрытые Proxy-контракты, которые позволяют менять логику без уведомления.\n3. Функционал блокировки продажи (Honeypot) или налог на продажу выше 10%.\n4. Наличие 'черных списков' (Blacklist) для кошельков пользователей.\n5. Ликвидность: заблокирована она или находится в руках деплоера.\n6. Наличие selfdestruct / delegatecall к неизвестным адресам.\n7. Скрытые функции вывода средств (withdraw без ограничений).\n8. Манипуляция с балансами (прямая запись в mapping без Transfer event).\n\nФормат ответа — строго JSON:\n{\"risk_score\": <0-100>, \"verdict\": \"SAFE|RISKY|SCAM\", \"red_flags\": [\"...\"], \"explanation\": \"...\"}\n\nОтвечай ТОЛЬКО JSON. Никаких пояснений вне структуры."
}
```

---

## 6. Пайплайн обработки (sequence)

```
1. WS Event → tx с contract creation
2. Extract: deployer, bytecode, address
3. ──► Redis Stream XADD
4. Consumer Group читает из Stream
5. FILTER PHASE (sync, <10ms):
   a. bytecode size check
   b. deployer nonce + balance (batch RPC)
   c. bytecode hash dedup (Redis SADD)
   d. known factory whitelist
   → if REJECT: HSET status=rejected, SKIP
6. HSET status=analyzing
7. ASYNC ANALYSIS (parallel):
   a. Decompile bytecode → pseudo-source
   b. POST DeepSeek API → risk JSON
   c. Check Uniswap/Raydium for liquidity pool
   d. (optional) Social scan
8. Aggregate results → risk_score
9. HSET status=done + all fields
10. INSERT INTO PostgreSQL (async)
11. If risk_score > 70 → Telegram alert
12. If risk_score < 30 AND liquidity > $10k → opportunity alert
```

**Latency target**: Event → Verdict < 3 секунды (без social scan).
