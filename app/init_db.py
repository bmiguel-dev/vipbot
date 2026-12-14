"""
Script de inicialização do banco de dados PostgreSQL (DDL + Seed inicial).
Pode ser executado no pre-deploy do Railway (`python -m app.init_db`) de forma idempotente.
"""
import sys
import asyncio
import os
import psycopg
from dotenv import load_dotenv

load_dotenv()

DDL_SQL = """
-- 1. Tabela de Planos disponíveis para assinatura VIP
CREATE TABLE IF NOT EXISTS planos (
    id SERIAL PRIMARY KEY,
    nome VARCHAR(50) NOT NULL UNIQUE,          -- Ex: 'Mensal', 'Semestral', 'Anual'
    duracao_dias INTEGER NOT NULL,             -- 30, 180 ou 365
    valor NUMERIC(10, 2) NOT NULL,             -- Preço em BRL
    descricao TEXT NOT NULL,                   -- Benefícios exibidos ao cliente
    ativo BOOLEAN NOT NULL DEFAULT TRUE
);

-- 2. Tabela de Clientes (Assinantes e Leads)
CREATE TABLE IF NOT EXISTS clientes (
    id SERIAL PRIMARY KEY,
    id_telegram BIGINT NOT NULL UNIQUE,        -- ID numérico único do usuário no Telegram
    nome VARCHAR(150) NOT NULL,                -- Nome capturado na interação
    plano_id INTEGER REFERENCES planos(id) ON DELETE SET NULL,
    data_vencimento TIMESTAMPTZ,               -- Data/hora limite do acesso VIP atual
    proximo_plano_id INTEGER REFERENCES planos(id) ON DELETE SET NULL, -- Fila de renovação antecipada
    status VARCHAR(20) NOT NULL DEFAULT 'vencido'
        CHECK (status IN ('ativo', 'banido', 'vencido'))
);

CREATE INDEX IF NOT EXISTS idx_clientes_status_vencimento
    ON clientes (status, data_vencimento);

-- 3. Tabela de Administradores do Bot
CREATE TABLE IF NOT EXISTS admins (
    id SERIAL PRIMARY KEY,
    nome VARCHAR(150) NOT NULL,
    id_telegram BIGINT NOT NULL UNIQUE
);

-- 4. Tabela de Transações (Controle de pagamentos e trava antifraude PIX/Email)
CREATE TABLE IF NOT EXISTS transacoes (
    id SERIAL PRIMARY KEY,
    codigo VARCHAR(120) NOT NULL UNIQUE,       -- ID do pagamento/PIX no Mercado Pago (evita duplicidade)
    email VARCHAR(255),                        -- E-mail do pagador retornado pelo gateway
    id_telegram BIGINT NOT NULL,               -- Conta do Telegram que iniciou/resgatou o pagamento
    plano_id INTEGER NOT NULL REFERENCES planos(id),
    valor NUMERIC(10, 2) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'pendente'
        CHECK (status IN ('pendente', 'aprovado', 'recusado', 'resgatado')),
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_transacoes_email ON transacoes (email);
CREATE INDEX IF NOT EXISTS idx_transacoes_telegram ON transacoes (id_telegram);

-- 5. Tabela de Vendas e Métricas Consolidadas
CREATE TABLE IF NOT EXISTS vendas (
    id SERIAL PRIMARY KEY,
    data_referencia DATE NOT NULL UNIQUE DEFAULT CURRENT_DATE,
    vendas_hoje INTEGER NOT NULL DEFAULT 0,
    vendas_ontem INTEGER NOT NULL DEFAULT 0,
    contas_ativas INTEGER NOT NULL DEFAULT 0,
    qtd_plano_anual INTEGER NOT NULL DEFAULT 0,
    qtd_plano_semestral INTEGER NOT NULL DEFAULT 0,
    qtd_plano_mensal INTEGER NOT NULL DEFAULT 0,
    qtd_renovacoes INTEGER NOT NULL DEFAULT 0
);

ALTER TABLE vendas
    ADD COLUMN IF NOT EXISTS qtd_renovacoes INTEGER NOT NULL DEFAULT 0;
"""

SEED_SQL = """
-- Garante que os 3 planos base existam (IDs 1, 2 e 3)
INSERT INTO planos (nome, duracao_dias, valor, descricao)
VALUES
    ('Mensal', 30, 49.90, 'Acesso total ao Grupo VIP por 30 dias + sinais diários.'),
    ('Semestral', 180, 239.90, 'Acesso VIP por 6 meses com 20% de desconto + suporte prioritário.'),
    ('Anual', 365, 399.90, 'Acesso VIP por 1 ano completo (melhor custo-benefício) + bônus exclusivos.')
ON CONFLICT (nome) DO NOTHING;

-- 1. Clientes fictícios (3 ativos, 3 vencidos, 1 banido)
INSERT INTO clientes (id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status)
VALUES
    -- ATIVOS
    (1001, 'Lucas Almeida', 1, NOW() + INTERVAL '20 days', NULL, 'ativo'),
    (1002, 'Mariana Costa', 2, NOW() + INTERVAL '120 days', 3, 'ativo'),
    (1003, 'Rafael Mendes', 3, NOW() + INTERVAL '300 days', NULL, 'ativo'),

    -- VENCIDOS (2 ex-assinantes + 1 lead que deu apenas /start)
    (1004, 'Camila Ferreira', 1, NOW() - INTERVAL '5 days', NULL, 'vencido'),
    (1005, 'Pedro Henrique (Lead)', NULL, NULL, NULL, 'vencido'),
    (1006, 'Juliana Rocha', 2, NOW() - INTERVAL '12 days', NULL, 'vencido'),

    -- BANIDO
    (1007, 'Carlos Eduardo', 1, NOW() - INTERVAL '2 days', NULL, 'banido')
ON CONFLICT (id_telegram) DO UPDATE SET
    nome = EXCLUDED.nome,
    plano_id = EXCLUDED.plano_id,
    data_vencimento = EXCLUDED.data_vencimento,
    proximo_plano_id = EXCLUDED.proximo_plano_id,
    status = EXCLUDED.status;

-- 2. Transações de exemplo (inclui e-mail vinculado ao cliente banido 1007)
INSERT INTO transacoes (codigo, email, id_telegram, plano_id, valor, status)
VALUES
    ('VIP-1001-TESTE01', 'lucas.almeida@teste.com', 1001, 1, 49.90, 'resgatado'),
    ('VIP-1002-TESTE02', 'mariana.costa@teste.com', 1002, 2, 239.90, 'resgatado'),
    ('VIP-1002-TESTE03', 'mariana.costa@teste.com', 1002, 3, 399.90, 'resgatado'),
    ('VIP-1003-TESTE04', 'rafael.mendes@teste.com', 1003, 3, 399.90, 'resgatado'),
    ('VIP-1007-TESTE05', 'carlos.banido@teste.com', 1007, 1, 49.90, 'resgatado')
ON CONFLICT (codigo) DO NOTHING;

-- 3. Métricas de vendas de ONTEM e HOJE
INSERT INTO vendas (
    data_referencia,
    vendas_hoje,
    vendas_ontem,
    qtd_plano_anual,
    qtd_plano_semestral,
    qtd_plano_mensal,
    qtd_renovacoes
)
VALUES
    (CURRENT_DATE - 1, 4, 2, 1, 1, 2, 1),
    (CURRENT_DATE, 3, 4, 1, 1, 1, 1)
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

    async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as conn:
        await conn.execute(DDL_SQL)
        await conn.execute(SEED_SQL)
        print("Banco de dados inicializado com sucesso (tabelas, planos e colunas atualizados).")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(init_database())