"""
Camada de Repositório: Atualiza e consulta os indicadores diários da tabela `vendas`
usando fuso America/Sao_Paulo (sem a coluna redundante `contas_ativas`).
"""

from psycopg import AsyncConnection
from app.domain.models import RelatorioVendas


class VendasRepository:
    async def registrar_venda_aprovada(
        self,
        conn: AsyncConnection,
        nome_plano: str,
        eh_renovacao: bool = False,
    ) -> None:
        plano_lower = nome_plano.strip().lower()
        inc_anual = 1 if "anual" in plano_lower else 0
        inc_semestral = 1 if "semestral" in plano_lower else 0
        inc_mensal = 1 if "mensal" in plano_lower else 0
        inc_renovacao = 1 if eh_renovacao else 0

        query = """
            INSERT INTO vendas (
                data_referencia,
                vendas_hoje,
                vendas_ontem,
                qtd_plano_anual,
                qtd_plano_semestral,
                qtd_plano_mensal,
                qtd_renovacoes
            )
            VALUES (
                (NOW() AT TIME ZONE 'America/Sao_Paulo')::date,
                1,
                COALESCE(
                    (
                        SELECT vendas_hoje
                        FROM vendas
                        WHERE data_referencia = (NOW() AT TIME ZONE 'America/Sao_Paulo')::date - 1
                    ),
                    0
                ),
                %s,
                %s,
                %s,
                %s
            )
            ON CONFLICT (data_referencia) DO UPDATE SET
                vendas_hoje = vendas.vendas_hoje + 1,
                qtd_plano_anual = vendas.qtd_plano_anual + %s,
                qtd_plano_semestral = vendas.qtd_plano_semestral + %s,
                qtd_plano_mensal = vendas.qtd_plano_mensal + %s,
                qtd_renovacoes = vendas.qtd_renovacoes + %s;
        """
        params = (
            inc_anual,
            inc_semestral,
            inc_mensal,
            inc_renovacao,
            inc_anual,
            inc_semestral,
            inc_mensal,
            inc_renovacao,
        )
        async with conn.cursor() as cur:
            await cur.execute(query, params)

    async def obter_relatorio_hoje(self, conn: AsyncConnection) -> RelatorioVendas:
        query = """
            SELECT
                vendas_hoje,
                vendas_ontem,
                qtd_plano_anual,
                qtd_plano_semestral,
                qtd_plano_mensal,
                qtd_renovacoes
            FROM vendas
            WHERE data_referencia = (NOW() AT TIME ZONE 'America/Sao_Paulo')::date;
        """
        async with conn.cursor() as cur:
            await cur.execute(query)
            row = await cur.fetchone()
            return RelatorioVendas(**row) if row else RelatorioVendas()

    async def obter_vendas_ontem(self, conn: AsyncConnection) -> int:
        query = """
            SELECT COALESCE(
                (
                    SELECT vendas_ontem
                    FROM vendas
                    WHERE data_referencia = (NOW() AT TIME ZONE 'America/Sao_Paulo')::date
                ),
                (
                    SELECT vendas_hoje
                    FROM vendas
                    WHERE data_referencia = (NOW() AT TIME ZONE 'America/Sao_Paulo')::date - 1
                ),
                0
            ) AS total_ontem;
        """
        async with conn.cursor() as cur:
            await cur.execute(query)
            row = await cur.fetchone()
            return int(row["total_ontem"]) if row else 0