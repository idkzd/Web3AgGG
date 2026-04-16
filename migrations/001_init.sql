-- DeFAI Tracker — Initial schema

CREATE TABLE IF NOT EXISTS contracts (
    id              BIGSERIAL PRIMARY KEY,
    chain           VARCHAR(16) NOT NULL,
    address         VARCHAR(66) NOT NULL UNIQUE,
    deployer        VARCHAR(66) NOT NULL,
    deploy_tx       VARCHAR(130) NOT NULL,
    bytecode_hash   VARCHAR(66) NOT NULL,
    bytecode_size   INT NOT NULL,
    block_number    BIGINT NOT NULL,
    deployed_at     TIMESTAMPTZ NOT NULL,
    discovered_at   TIMESTAMPTZ DEFAULT now(),

    filter_passed   BOOLEAN NOT NULL DEFAULT false,
    filter_reason   TEXT,

    risk_score      SMALLINT,
    verdict         VARCHAR(8),
    red_flags       JSONB DEFAULT '[]',
    llm_explanation TEXT,
    llm_model       VARCHAR(64),
    llm_latency_ms  INT,

    liquidity_pool  VARCHAR(66),
    liquidity_locked BOOLEAN,
    liquidity_amount NUMERIC(30,18),

    social_mentions INT DEFAULT 0,
    social_sentiment FLOAT,

    created_at      TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_contracts_chain_deployed ON contracts(chain, deployed_at DESC);
CREATE INDEX IF NOT EXISTS idx_contracts_risk ON contracts(risk_score DESC) WHERE risk_score IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_contracts_deployer ON contracts(deployer);
CREATE INDEX IF NOT EXISTS idx_contracts_bytecode ON contracts(bytecode_hash);
