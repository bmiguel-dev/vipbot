"""
Script de inicialização e migração idempotente do PostgreSQL (DDL + planos base).
Pode ser executado no pre-deploy do Railway (`python -m app.init_db`).
Para carregar os clientes fictícios de teste localmente, defina LOAD_TEST_SEED=true no .env.
"""

import asyncio
import os
import sys
import psycopg
from dotenv import load_dotenv

load_dotenv()

DDL_SQL = """
-- 1. Tabela de Planos
CREATE TABLE IF NOT EXISTS planos (
    id SERIAL PRIMARY KEY,
    nome VARCHAR(50) NOT NULL UNIQUE,
    duracao_dias INTEGER NOT NULL,
    valor NUMERIC(10, 2) NOT NULL,
    descricao TEXT NOT NULL,
    ativo BOOLEAN NOT NULL DEFAULT TRUE
);

-- 2. Tabela de Clientes (agora com status 'frio' e criado_em)
CREATE TABLE IF NOT EXISTS clientes (
    id SERIAL PRIMARY KEY,
    id_telegram BIGINT NOT NULL UNIQUE,
    nome VARCHAR(150) NOT NULL,
    plano_id INTEGER REFERENCES planos(id) ON DELETE SET NULL,
    data_vencimento TIMESTAMPTZ,
    proximo_plano_id INTEGER REFERENCES planos(id) ON DELETE SET NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'frio'
        CHECK (status IN ('frio', 'ativo', 'banido', 'vencido')),
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE clientes
    ADD COLUMN IF NOT EXISTS criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE clientes
    ALTER COLUMN status SET DEFAULT 'frio';

DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN (
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'clientes'::regclass
          AND c.contype = 'c'
          AND a.attname = 'status'
    ) LOOP
        EXECUTE format('ALTER TABLE clientes DROP CONSTRAINT %I', r.conname);
    END LOOP;
    ALTER TABLE clientes
        ADD CONSTRAINT clientes_status_check
        CHECK (status IN ('frio', 'ativo', 'banido', 'vencido'));
END $$;

CREATE INDEX IF NOT EXISTS idx_clientes_status_vencimento
    ON clientes (status, data_vencimento);

-- 3. Tabela de Administradores
CREATE TABLE IF NOT EXISTS admins (
    id SERIAL PRIMARY KEY,
    nome VARCHAR(150) NOT NULL,
    id_telegram BIGINT NOT NULL UNIQUE
);

-- 4. Tabela de Transações (agora com 'reembolsado', pago_em, reembolsado_em e flags)
CREATE TABLE IF NOT EXISTS transacoes (
    id SERIAL PRIMARY KEY,
    codigo VARCHAR(120) NOT NULL UNIQUE,
    email VARCHAR(255),
    id_telegram BIGINT NOT NULL,
    plano_id INTEGER NOT NULL REFERENCES planos(id),
    valor NUMERIC(10, 2) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pendente'
        CHECK (status IN ('pendente', 'aprovado', 'recusado', 'resgatado', 'reembolsado')),
    eh_renovacao BOOLEAN NOT NULL DEFAULT FALSE,
    eh_primeira_compra BOOLEAN NOT NULL DEFAULT FALSE,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    pago_em TIMESTAMPTZ,
    reembolsado_em TIMESTAMPTZ,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE transacoes
    ADD COLUMN IF NOT EXISTS eh_renovacao BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE transacoes
    ADD COLUMN IF NOT EXISTS eh_primeira_compra BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE transacoes
    ADD COLUMN IF NOT EXISTS pago_em TIMESTAMPTZ;
ALTER TABLE transacoes
    ADD COLUMN IF NOT EXISTS reembolsado_em TIMESTAMPTZ;

DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN (
        SELECT c.conname
        FROM pg_constraint c
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey)
        WHERE c.conrelid = 'transacoes'::regclass
          AND c.contype = 'c'
          AND a.attname = 'status'
    ) LOOP
        EXECUTE format('ALTER TABLE transacoes DROP CONSTRAINT %I', r.conname);
    END LOOP;
    ALTER TABLE transacoes
        ADD CONSTRAINT transacoes_status_check
        CHECK (status IN ('pendente', 'aprovado', 'recusado', 'resgatado', 'reembolsado'));
END $$;

UPDATE transacoes
SET pago_em = COALESCE(pago_em, atualizado_em)
WHERE status IN ('resgatado', 'reembolsado')
  AND pago_em IS NULL;

CREATE INDEX IF NOT EXISTS idx_transacoes_email ON transacoes (email);
CREATE INDEX IF NOT EXISTS idx_transacoes_telegram ON transacoes (id_telegram);
CREATE INDEX IF NOT EXISTS idx_transacoes_pago_em ON transacoes (pago_em);
CREATE INDEX IF NOT EXISTS idx_transacoes_reembolsado_em ON transacoes (reembolsado_em);

-- 5. Tabela de Vendas (sem a coluna redundante contas_ativas)
CREATE TABLE IF NOT EXISTS vendas (
    id SERIAL PRIMARY KEY,
    data_referencia DATE NOT NULL UNIQUE DEFAULT CURRENT_DATE,
    vendas_hoje INTEGER NOT NULL DEFAULT 0,
    vendas_ontem INTEGER NOT NULL DEFAULT 0,
    qtd_plano_anual INTEGER NOT NULL DEFAULT 0,
    qtd_plano_semestral INTEGER NOT NULL DEFAULT 0,
    qtd_plano_mensal INTEGER NOT NULL DEFAULT 0,
    qtd_renovacoes INTEGER NOT NULL DEFAULT 0
);

ALTER TABLE vendas
    ADD COLUMN IF NOT EXISTS qtd_renovacoes INTEGER NOT NULL DEFAULT 0;
ALTER TABLE vendas
    DROP COLUMN IF EXISTS contas_ativas;

-- 6. Snapshots para logs diários e fechamento mensal (retenção/adesão real)
CREATE TABLE IF NOT EXISTS logs_diarios_snapshot (
    data_ref DATE PRIMARY KEY,
    contas_ativas_total INTEGER NOT NULL DEFAULT 0,
    ativos_por_plano JSONB NOT NULL DEFAULT '{}'::jsonb,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS fechamentos_mensais (
    mes_ref DATE PRIMARY KEY,
    contas_ativas_total INTEGER NOT NULL DEFAULT 0,
    ativos_por_plano JSONB NOT NULL DEFAULT '{}'::jsonb,
    ids_ativos_snapshot BIGINT[] NOT NULL DEFAULT ARRAY[]::BIGINT[],
    taxa_adesao_pct NUMERIC(6, 2) NOT NULL DEFAULT 0.00,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

PLANOS_BASE_SQL = """
INSERT INTO planos (nome, duracao_dias, valor, descricao)
VALUES
    ('Mensal', 30, 49.90, 'Acesso total ao Grupo VIP por 30 dias + sinais diários.'),
    ('Semestral', 180, 239.90, 'Acesso VIP por 6 meses com 20% de desconto + suporte prioritário.'),
    ('Anual', 365, 399.90, 'Acesso VIP por 1 ano completo (melhor custo-benefício) + bônus exclusivos.')
ON CONFLICT (nome) DO NOTHING;
"""

SEED_TESTE_SQL = """
-- Clientes fictícios (3 ativos, 2 vencidos, 1 frio, 1 banido)
INSERT INTO clientes (id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status)
VALUES
    (1001, 'Lucas Almeida', 1, NOW() + INTERVAL '20 days', NULL, 'ativo'),
    (1002, 'Mariana Costa', 2, NOW() + INTERVAL '120 days', 3, 'ativo'),
    (1003, 'Rafael Mendes', 3, NOW() + INTERVAL '300 days', NULL, 'ativo'),
    (1004, 'Camila Ferreira', 1, NOW() - INTERVAL '5 days', NULL, 'vencido'),
    (1005, 'Pedro Henrique (Lead)', NULL, NULL, NULL, 'frio'),
    (1006, 'Juliana Rocha', 2, NOW() - INTERVAL '12 days', NULL, 'vencido'),
    (1007, 'Carlos Eduardo', 1, NOW() - INTERVAL '2 days', NULL, 'banido')
ON CONFLICT (id_telegram) DO UPDATE SET
    nome = EXCLUDED.nome,
    plano_id = EXCLUDED.plano_id,
    data_vencimento = EXCLUDED.data_vencimento,
    proximo_plano_id = EXCLUDED.proximo_plano_id,
    status = EXCLUDED.status;

INSERT INTO transacoes (
    codigo, email, id_telegram, plano_id, valor, status,
    eh_renovacao, eh_primeira_compra, pago_em
)
VALUES
    ('VIP-1001-TESTE01', 'lucas.almeida@teste.com', 1001, 1, 49.90, 'resgatado', FALSE, TRUE, NOW() - INTERVAL '10 days'),
    ('VIP-1002-TESTE02', 'mariana.costa@teste.com', 1002, 2, 239.90, 'resgatado', FALSE, TRUE, NOW() - INTERVAL '60 days'),
    ('VIP-1002-TESTE03', 'mariana.costa@teste.com', 1002, 3, 399.90, 'resgatado', TRUE, FALSE, NOW() - INTERVAL '1 day'),
    ('VIP-1003-TESTE04', 'rafael.mendes@teste.com', 1003, 3, 399.90, 'resgatado', FALSE, TRUE, NOW()),
    ('VIP-1007-TESTE05', 'carlos.banido@teste.com', 1007, 1, 49.90, 'resgatado', FALSE, TRUE, NOW() - INTERVAL '32 days')
ON CONFLICT (codigo) DO NOTHING;

INSERT INTO vendas (
    data_referencia, vendas_hoje, vendas_ontem,
    qtd_plano_anual, qtd_plano_semestral, qtd_plano_mensal, qtd_renovacoes
)
VALUES
    ((NOW() AT TIME ZONE 'America/Sao_Paulo')::date - 1, 4, 2, 1, 1, 2, 1),
    ((NOW() AT TIME ZONE 'America/Sao_Paulo')::date, 3, 4, 1, 1, 1, 1)
ON CONFLICT (data_referencia) DO UPDATE SET
    vendas_hoje = EXCLUDED.vendas_hoje,
    vendas_ontem = EXCLUDED.vendas_ontem,
    qtd_plano_anual = EXCLUDED.qtd_plano_anual,
    qtd_plano_semestral = EXCLUDED.qtd_plano_semestral,
    qtd_plano_mensal = EXCLUDED.qtd_plano_mensal,
    qtd_renovacoes = EXCLUDED.qtd_renovacoes;
"""


async def init_database() -> None:
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        raise RuntimeError("Variável DATABASE_URL não configurada no ambiente.")

    carregar_teste = os.getenv("LOAD_TEST_SEED", "false").strip().lower() == "true"

    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        await conn.execute(DDL_SQL)
        await conn.execute(PLANOS_BASE_SQL)
        if carregar_teste:
            await conn.execute(SEED_TESTE_SQL)
            print("Banco inicializado + seed de TESTE aplicada (LOAD_TEST_SEED=true).")
        else:
            print("Banco inicializado com sucesso (DDL + planos base, sem seed de teste).")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(init_database())