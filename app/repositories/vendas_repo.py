"""
Camada de Repositório: Atualiza e consulta os indicadores consolidados da tabela `vendas`.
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
        """
        Atualiza de forma atômica os contadores do dia atual (`CURRENT_DATE`),
        incrementando `vendas_hoje`, `contas_ativas`, `qtd_renovacoes` (quando aplicável)
        e o contador específico do plano vendido.
        """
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
                contas_ativas,
                qtd_plano_anual,
                qtd_plano_semestral,
                qtd_plano_mensal,
                qtd_renovacoes
            )
            VALUES (
                CURRENT_DATE,
                1,
                COALESCE((SELECT vendas_hoje FROM vendas WHERE data_referencia = CURRENT_DATE - 1), 0),
                (SELECT COUNT(*) FROM clientes WHERE status = 'ativo'),
                %s,
                %s,
                %s,
                %s
            )
            ON CONFLICT (data_referencia) DO UPDATE SET
                vendas_hoje = vendas.vendas_hoje + 1,
                contas_ativas = (SELECT COUNT(*) FROM clientes WHERE status = 'ativo'),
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
                contas_ativas,
                qtd_plano_anual,
                qtd_plano_semestral,
                qtd_plano_mensal,
                qtd_renovacoes
            FROM vendas
            WHERE data_referencia = CURRENT_DATE;
        """
        async with conn.cursor() as cur:
            await cur.execute(query)
            row = await cur.fetchone()
            return RelatorioVendas(**row) if row else RelatorioVendas()

    async def obter_vendas_ontem(self, conn: AsyncConnection) -> int:
        """
        Busca `vendas_ontem` da linha de hoje ou, caso ainda não tenha ocorrido
        nenhuma venda hoje, busca `vendas_hoje` diretamente do registro de ontem.
        """
        query = """
            SELECT COALESCE(
                (SELECT vendas_ontem FROM vendas WHERE data_referencia = CURRENT_DATE),
                (SELECT vendas_hoje FROM vendas WHERE data_referencia = CURRENT_DATE - 1),
                0
            ) AS total_ontem;
        """
        async with conn.cursor() as cur:
            await cur.execute(query)
            row = await cur.fetchone()
            return int(row["total_ontem"]) if row else 0