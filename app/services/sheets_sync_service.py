"""
Camada de Serviço / Background Worker:
1. Promove renovações agendadas (`proximo_plano_id`) e expira assinaturas vencidas.
2. Grava snapshots diário (`logs_diarios_snapshot`) e mensal (`fechamentos_mensais`).
3. Consome dirty flags do Redis e atualiza as 5 abas do Google Sheets em lote.
"""

import asyncio
from datetime import date, timedelta
from decimal import Decimal
import logging
import time
from typing import Any
from aiogram import Bot
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
import redis.asyncio as redis
from app.core.config import Settings
from app.core.timezone import (
    agora_br,
    formatar_data_br,
    formatar_dt_br,
    formatar_mes_ano_br,
    hoje_br,
)
from app.infrastructure.redis_client import (
    ABA_CLIENTES,
    ABA_LOG_DIAS,
    ABA_LOG_MES,
    ABA_METRICAS_TOTAL,
    ABA_TRANSACOES,
    TODAS_ABAS_SINCRONIZADAS,
    coletar_abas_sujas,
    marcar_abas_sujas,
)
from app.integrations.google_sheets import GoogleSheetsClient
from app.repositories.cliente_repo import ClienteRepository
from app.repositories.plano_repo import PlanoRepository
from app.repositories.transacao_repo import TransacaoRepository

logger = logging.getLogger(__name__)


def _num(valor: Decimal | float | int | None) -> float:
    return round(float(valor or 0), 2)


def _primeiro_dia_mes(d: date) -> date:
    return date(d.year, d.month, 1)


def _mes_anterior(d: date) -> date:
    return _primeiro_dia_mes(_primeiro_dia_mes(d) - timedelta(days=1))


def _classificar_tipo_venda(eh_primeira_compra: bool, eh_renovacao: bool) -> str:
    if eh_primeira_compra:
        return "Nova"
    if eh_renovacao:
        return "Renovação Antecipada"
    return "Reativação"


class SheetsSyncService:
    CABECALHO_TRANSACOES = [
        "ID",
        "Data Criação",
        "Data Pagamento",
        "Data Reembolso",
        "Código",
        "ID Telegram",
        "Nome Cliente",
        "E-mail",
        "Plano",
        "Tipo",
        "Valor (R$)",
        "Status",
    ]

    CABECALHO_CLIENTES = [
        "ID Telegram",
        "Nome",
        "Status",
        "Plano Atual",
        "Data Vencimento",
        "Próximo Plano",
        "Data Entrada",
    ]

    def __init__(
        self,
        settings: Settings,
        sheets_client: GoogleSheetsClient,
        cliente_repo: ClienteRepository,
        plano_repo: PlanoRepository,
        transacao_repo: TransacaoRepository,
    ) -> None:
        self.settings = settings
        self.sheets_client = sheets_client
        self.cliente_repo = cliente_repo
        self.plano_repo = plano_repo
        self.transacao_repo = transacao_repo

    # ------------------------------------------------------------------
    # Manutenção automática: Expiração, Fila de Renovação e Snapshots
    # ------------------------------------------------------------------
    async def processar_expiracoes(
        self, conn: AsyncConnection, redis_client: redis.Redis
    ) -> int:
        promovidos, expirados = await self.cliente_repo.processar_vencimentos(conn)
        total = promovidos + expirados
        if total > 0:
            logger.info(
                "Manutenção de vencimentos: %s renovado(s) pela fila, %s expirado(s).",
                promovidos,
                expirados,
            )
            await marcar_abas_sujas(
                redis_client,
                [ABA_CLIENTES, ABA_LOG_DIAS, ABA_LOG_MES, ABA_METRICAS_TOTAL],
            )
        return total

    async def capturar_snapshots(self, conn: AsyncConnection) -> None:
        hoje = hoje_br()
        mes_atual = _primeiro_dia_mes(hoje)
        mes_ant = _mes_anterior(hoje)

        ativos_por_plano, ids_ativos = await self.cliente_repo.obter_snapshot_ativos(conn)
        total_ativos = len(ids_ativos)
        ativos_json = {str(k): v for k, v in ativos_por_plano.items()}

        async with conn.cursor() as cur:
            # Snapshot diário (atualiza apenas o dia corrente; dias passados ficam preservados)
            await cur.execute(
                """
                INSERT INTO logs_diarios_snapshot (data_ref, contas_ativas_total, ativos_por_plano, atualizado_em)
                VALUES (%s, %s, %s, NOW())
                ON CONFLICT (data_ref) DO UPDATE SET
                    contas_ativas_total = EXCLUDED.contas_ativas_total,
                    ativos_por_plano = EXCLUDED.ativos_por_plano,
                    atualizado_em = NOW();
                """,
                (hoje, total_ativos, Jsonb(ativos_json)),
            )

            # Busca snapshot de IDs ativos do mês anterior para calcular retenção/adesão real
            await cur.execute(
                """
                SELECT ids_ativos_snapshot
                FROM fechamentos_mensais
                WHERE mes_ref = %s;
                """,
                (mes_ant,),
            )
            row_ant = await cur.fetchone()
            ids_ant = set(row_ant["ids_ativos_snapshot"] or []) if row_ant else set()
            ids_atual_set = set(ids_ativos)

            if ids_ant:
                retidos = len(ids_atual_set & ids_ant)
                taxa_adesao = round((retidos / len(ids_ant)) * 100.0, 2)
            else:
                taxa_adesao = 0.0

            await cur.execute(
                """
                INSERT INTO fechamentos_mensais (
                    mes_ref,
                    contas_ativas_total,
                    ativos_por_plano,
                    ids_ativos_snapshot,
                    taxa_adesao_pct,
                    atualizado_em
                )
                VALUES (%s, %s, %s, %s::bigint[], %s, NOW())
                ON CONFLICT (mes_ref) DO UPDATE SET
                    contas_ativas_total = EXCLUDED.contas_ativas_total,
                    ativos_por_plano = EXCLUDED.ativos_por_plano,
                    ids_ativos_snapshot = EXCLUDED.ids_ativos_snapshot,
                    taxa_adesao_pct = EXCLUDED.taxa_adesao_pct,
                    atualizado_em = NOW();
                """,
                (mes_atual, total_ativos, Jsonb(ativos_json), ids_ativos, taxa_adesao),
            )

    # ------------------------------------------------------------------
    # Montagem das matrizes das 5 abas
    # ------------------------------------------------------------------
    async def _montar_log_dias(self, conn: AsyncConnection) -> list[list[Any]]:
        planos = await self.plano_repo.listar_todos(conn)
        cabecalho = [
            "Data",
            "Faturamento Bruto (R$)",
            "Valor Reembolsado (R$)",
            "Faturamento Líquido (R$)",
            "Vendas (Qtd)",
            *[f"Qtd {p.nome}" for p in planos],
            *[f"Fat. {p.nome} (R$)" for p in planos],
            "Contas Ativas (Total)",
            *[f"Ativas {p.nome}" for p in planos],
            "Leads Frios Novos",
            "Reembolsos (Qtd)",
        ]

        dados: dict[date, dict[str, Any]] = {}

        def bucket(d: date) -> dict[str, Any]:
            if d not in dados:
                dados[d] = {
                    "fat_bruto": 0.0,
                    "val_reemb": 0.0,
                    "vendas_qtd": 0,
                    "qtd_plano": {},
                    "fat_plano": {},
                    "ativas_total": 0,
                    "ativas_plano": {},
                    "leads": 0,
                    "reemb_qtd": 0,
                }
            return dados[d]

        async with conn.cursor() as cur:
            # Vendas aprovadas (agrupadas pelo dia do pagamento em BRT)
            await cur.execute(
                """
                SELECT
                    (pago_em AT TIME ZONE 'America/Sao_Paulo')::date AS dia,
                    plano_id,
                    COUNT(*) AS qtd,
                    COALESCE(SUM(valor), 0) AS total
                FROM transacoes
                WHERE status IN ('resgatado', 'reembolsado')
                  AND pago_em IS NOT NULL
                GROUP BY dia, plano_id;
                """
            )
            for row in await cur.fetchall():
                b = bucket(row["dia"])
                pid = int(row["plano_id"])
                qtd = int(row["qtd"])
                val = _num(row["total"])
                b["vendas_qtd"] += qtd
                b["fat_bruto"] = round(b["fat_bruto"] + val, 2)
                b["qtd_plano"][pid] = b["qtd_plano"].get(pid, 0) + qtd
                b["fat_plano"][pid] = round(b["fat_plano"].get(pid, 0.0) + val, 2)

            # Reembolsos (agrupados pelo dia do estorno em BRT)
            await cur.execute(
                """
                SELECT
                    (reembolsado_em AT TIME ZONE 'America/Sao_Paulo')::date AS dia,
                    COUNT(*) AS qtd,
                    COALESCE(SUM(valor), 0) AS total
                FROM transacoes
                WHERE status = 'reembolsado'
                  AND reembolsado_em IS NOT NULL
                GROUP BY dia;
                """
            )
            for row in await cur.fetchall():
                b = bucket(row["dia"])
                b["reemb_qtd"] += int(row["qtd"])
                b["val_reemb"] = round(b["val_reemb"] + _num(row["total"]), 2)

            # Novos leads capturados por dia
            await cur.execute(
                """
                SELECT
                    (criado_em AT TIME ZONE 'America/Sao_Paulo')::date AS dia,
                    COUNT(*) AS qtd
                FROM clientes
                GROUP BY dia;
                """
            )
            for row in await cur.fetchall():
                bucket(row["dia"])["leads"] += int(row["qtd"])

            # Snapshots de contas ativas
            await cur.execute(
                """
                SELECT data_ref, contas_ativas_total, ativos_por_plano
                FROM logs_diarios_snapshot;
                """
            )
            for row in await cur.fetchall():
                b = bucket(row["data_ref"])
                b["ativas_total"] = int(row["contas_ativas_total"])
                b["ativas_plano"] = {
                    int(k): int(v) for k, v in (row["ativos_por_plano"] or {}).items()
                }

        linhas: list[list[Any]] = [cabecalho]
        for dia in sorted(dados.keys()):
            b = dados[dia]
            fat_liq = round(b["fat_bruto"] - b["val_reemb"], 2)
            linhas.append(
                [
                    formatar_data_br(dia),
                    b["fat_bruto"],
                    b["val_reemb"],
                    fat_liq,
                    b["vendas_qtd"],
                    *[b["qtd_plano"].get(p.id, 0) for p in planos],
                    *[b["fat_plano"].get(p.id, 0.0) for p in planos],
                    b["ativas_total"],
                    *[b["ativas_plano"].get(p.id, 0) for p in planos],
                    b["leads"],
                    b["reemb_qtd"],
                ]
            )
        return linhas

    async def _montar_log_mes(self, conn: AsyncConnection) -> list[list[Any]]:
        planos = await self.plano_repo.listar_todos(conn)
        cabecalho = [
            "Mês/Ano",
            "Faturamento Bruto (R$)",
            "Valor Reembolsado (R$)",
            "Faturamento Líquido (R$)",
            "Vendas (Qtd)",
            *[f"Qtd {p.nome}" for p in planos],
            *[f"Fat. {p.nome} (R$)" for p in planos],
            "Contas Ativas (Total)",
            *[f"Ativas {p.nome}" for p in planos],
            "Clientes Novos",
            "Renovações (Qtd)",
            "Leads Frios Novos",
            "Taxa Adesão (%)",
            "Reembolsos (Qtd)",
        ]

        dados: dict[date, dict[str, Any]] = {}

        def bucket(mes: date) -> dict[str, Any]:
            mes_norm = _primeiro_dia_mes(mes)
            if mes_norm not in dados:
                dados[mes_norm] = {
                    "fat_bruto": 0.0,
                    "val_reemb": 0.0,
                    "vendas_qtd": 0,
                    "qtd_plano": {},
                    "fat_plano": {},
                    "ativas_total": 0,
                    "ativas_plano": {},
                    "clientes_novos": 0,
                    "renovacoes": 0,
                    "leads": 0,
                    "taxa_adesao": 0.0,
                    "reemb_qtd": 0,
                }
            return dados[mes_norm]

        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT
                    DATE_TRUNC('month', pago_em AT TIME ZONE 'America/Sao_Paulo')::date AS mes,
                    plano_id,
                    COUNT(*) AS qtd,
                    COALESCE(SUM(valor), 0) AS total,
                    SUM(CASE WHEN eh_primeira_compra THEN 1 ELSE 0 END) AS novos,
                    SUM(CASE WHEN eh_renovacao THEN 1 ELSE 0 END) AS renovs
                FROM transacoes
                WHERE status IN ('resgatado', 'reembolsado')
                  AND pago_em IS NOT NULL
                GROUP BY mes, plano_id;
                """
            )
            for row in await cur.fetchall():
                b = bucket(row["mes"])
                pid = int(row["plano_id"])
                qtd = int(row["qtd"])
                val = _num(row["total"])
                b["vendas_qtd"] += qtd
                b["fat_bruto"] = round(b["fat_bruto"] + val, 2)
                b["qtd_plano"][pid] = b["qtd_plano"].get(pid, 0) + qtd
                b["fat_plano"][pid] = round(b["fat_plano"].get(pid, 0.0) + val, 2)
                b["clientes_novos"] += int(row["novos"] or 0)
                b["renovacoes"] += int(row["renovs"] or 0)

            await cur.execute(
                """
                SELECT
                    DATE_TRUNC('month', reembolsado_em AT TIME ZONE 'America/Sao_Paulo')::date AS mes,
                    COUNT(*) AS qtd,
                    COALESCE(SUM(valor), 0) AS total
                FROM transacoes
                WHERE status = 'reembolsado'
                  AND reembolsado_em IS NOT NULL
                GROUP BY mes;
                """
            )
            for row in await cur.fetchall():
                b = bucket(row["mes"])
                b["reemb_qtd"] += int(row["qtd"])
                b["val_reemb"] = round(b["val_reemb"] + _num(row["total"]), 2)

            await cur.execute(
                """
                SELECT
                    DATE_TRUNC('month', criado_em AT TIME ZONE 'America/Sao_Paulo')::date AS mes,
                    COUNT(*) AS qtd
                FROM clientes
                GROUP BY mes;
                """
            )
            for row in await cur.fetchall():
                bucket(row["mes"])["leads"] += int(row["qtd"])

            await cur.execute(
                """
                SELECT mes_ref, contas_ativas_total, ativos_por_plano, taxa_adesao_pct
                FROM fechamentos_mensais;
                """
            )
            for row in await cur.fetchall():
                b = bucket(row["mes_ref"])
                b["ativas_total"] = int(row["contas_ativas_total"])
                b["ativas_plano"] = {
                    int(k): int(v) for k, v in (row["ativos_por_plano"] or {}).items()
                }
                b["taxa_adesao"] = _num(row["taxa_adesao_pct"])

        linhas: list[list[Any]] = [cabecalho]
        for mes in sorted(dados.keys()):
            b = dados[mes]
            fat_liq = round(b["fat_bruto"] - b["val_reemb"], 2)
            linhas.append(
                [
                    formatar_mes_ano_br(mes),
                    b["fat_bruto"],
                    b["val_reemb"],
                    fat_liq,
                    b["vendas_qtd"],
                    *[b["qtd_plano"].get(p.id, 0) for p in planos],
                    *[b["fat_plano"].get(p.id, 0.0) for p in planos],
                    b["ativas_total"],
                    *[b["ativas_plano"].get(p.id, 0) for p in planos],
                    b["clientes_novos"],
                    b["renovacoes"],
                    b["leads"],
                    b["taxa_adesao"],
                    b["reemb_qtd"],
                ]
            )
        return linhas

    async def _montar_clientes(self, conn: AsyncConnection) -> list[list[Any]]:
        rows = await self.cliente_repo.listar_todos_para_planilha(conn)
        linhas: list[list[Any]] = [self.CABECALHO_CLIENTES]
        for r in rows:
            linhas.append(
                [
                    int(r["id_telegram"]),
                    r["nome"],
                    r["status"],
                    r["plano_nome"] or "",
                    formatar_dt_br(r["data_vencimento"]),
                    r["proximo_plano_nome"] or "",
                    formatar_dt_br(r["criado_em"]),
                ]
            )
        return linhas

    async def _montar_transacoes_linhas(
        self, conn: AsyncConnection, ids: list[int] | None = None
    ) -> list[list[Any]]:
        rows = await self.transacao_repo.listar_para_planilha(conn, ids=ids)
        linhas: list[list[Any]] = []
        for r in rows:
            linhas.append(
                [
                    int(r["id"]),
                    formatar_dt_br(r["criado_em"]),
                    formatar_dt_br(r["pago_em"]),
                    formatar_dt_br(r["reembolsado_em"]),
                    r["codigo"],
                    int(r["id_telegram"]),
                    r["cliente_nome"] or "",
                    r["email"] or "",
                    r["plano_nome"] or "",
                    _classificar_tipo_venda(
                        bool(r["eh_primeira_compra"]), bool(r["eh_renovacao"])
                    ),
                    _num(r["valor"]),
                    r["status"],
                ]
            )
        return linhas

    async def _montar_metricas_total(self, conn: AsyncConnection) -> list[list[Any]]:
        planos = await self.plano_repo.listar_todos(conn)
        contagem_status = await self.cliente_repo.contar_todos_status(conn)
        ativos_por_plano, ids_ativos = await self.cliente_repo.obter_snapshot_ativos(conn)
        total_ativos = len(ids_ativos)

        async with conn.cursor() as cur:
            # Acumulado geral
            await cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE status IN ('resgatado', 'reembolsado')) AS vendas_qtd,
                    COALESCE(SUM(valor) FILTER (WHERE status IN ('resgatado', 'reembolsado')), 0) AS fat_bruto,
                    COALESCE(SUM(valor) FILTER (WHERE status = 'reembolsado'), 0) AS val_reemb,
                    COUNT(*) FILTER (WHERE status = 'reembolsado') AS reemb_qtd,
                    MIN((pago_em AT TIME ZONE 'America/Sao_Paulo')::date)
                        FILTER (WHERE status IN ('resgatado', 'reembolsado') AND pago_em IS NOT NULL) AS primeira_venda
                FROM transacoes;
                """
            )
            acc = await cur.fetchone()
            vendas_totais = int(acc["vendas_qtd"] or 0)
            fat_bruto_total = _num(acc["fat_bruto"])
            reemb_total = _num(acc["val_reemb"])
            fat_liq_total = round(fat_bruto_total - reemb_total, 2)
            ticket_medio = round(fat_bruto_total / vendas_totais, 2) if vendas_totais > 0 else 0.0
            primeira_venda: date | None = acc["primeira_venda"]

            # Janela últimos 90 dias (média diária)
            hoje = hoje_br()
            inicio_90d = hoje - timedelta(days=89)
            await cur.execute(
                """
                SELECT
                    COUNT(*) AS qtd,
                    COALESCE(SUM(valor), 0) AS total
                FROM transacoes
                WHERE status IN ('resgatado', 'reembolsado')
                  AND pago_em IS NOT NULL
                  AND (pago_em AT TIME ZONE 'America/Sao_Paulo')::date >= %s;
                """,
                (inicio_90d,),
            )
            r90 = await cur.fetchone()
            qtd_90d = int(r90["qtd"] or 0)
            fat_90d = _num(r90["total"])
            dias_ativos = (
                max(1, min(90, (hoje - primeira_venda).days + 1)) if primeira_venda else 1
            )

            # Últimos 3 meses (média mensal de vendas/faturamento)
            mes_limite = _mes_anterior(_mes_anterior(hoje))
            await cur.execute(
                """
                SELECT
                    DATE_TRUNC('month', pago_em AT TIME ZONE 'America/Sao_Paulo')::date AS mes,
                    COUNT(*) AS qtd,
                    COALESCE(SUM(valor), 0) AS total
                FROM transacoes
                WHERE status IN ('resgatado', 'reembolsado')
                  AND pago_em IS NOT NULL
                  AND DATE_TRUNC('month', pago_em AT TIME ZONE 'America/Sao_Paulo')::date >= %s
                GROUP BY mes;
                """,
                (mes_limite,),
            )
            meses_rows = await cur.fetchall()
            div_meses = max(1, min(3, len(meses_rows)))
            fat_3m = sum(_num(r["total"]) for r in meses_rows)
            qtd_3m = sum(int(r["qtd"] or 0) for r in meses_rows)

            # Taxa média de adesão dos últimos 3 meses fechados/registrados com base anterior (>0)
            await cur.execute(
                """
                SELECT taxa_adesao_pct
                FROM fechamentos_mensais
                WHERE taxa_adesao_pct > 0
                ORDER BY mes_ref DESC
                LIMIT 3;
                """
            )
            adesao_rows = await cur.fetchall()
            media_adesao_3m = (
                round(sum(_num(r["taxa_adesao_pct"]) for r in adesao_rows) / len(adesao_rows), 2)
                if adesao_rows
                else 0.0
            )

        linhas: list[list[Any]] = [
            ["Métrica", "Valor", "Observação"],
            ["Atualizado em", formatar_dt_br(agora_br()), "Horário de Brasília"],
            ["--- BASE ATUAL ---", "", ""],
            ["Contas Ativas (Total)", total_ativos, "Status = 'ativo' agora"],
        ]

        for p in planos:
            qtd_p = ativos_por_plano.get(p.id, 0)
            pct_p = round((qtd_p / total_ativos) * 100.0, 2) if total_ativos > 0 else 0.0
            linhas.append([f"Ativos — {p.nome}", qtd_p, f"{pct_p:.2f}% da base ativa"])

        linhas.extend(
            [
                ["Leads Frios", contagem_status.get("frio", 0), "Enviaram /start mas nunca compraram"],
                ["Ex-Assinantes (Vencidos)", contagem_status.get("vencido", 0), "Já assinaram e expiraram"],
                ["Banidos", contagem_status.get("banido", 0), "Bloqueados no sistema"],
                ["--- ACUMULADO GERAL ---", "", ""],
                ["Faturamento Bruto Acumulado (R$)", fat_bruto_total, "Soma de resgatadas + reembolsadas"],
                ["Reembolsos Acumulados (R$)", reemb_total, f"{int(acc['reemb_qtd'] or 0)} transação(ões)"],
                ["Faturamento Líquido Acumulado (R$)", fat_liq_total, "Bruto menos reembolsos"],
                ["Vendas Totais Acumuladas (Qtd)", vendas_totais, "Total histórico"],
                ["Ticket Médio Geral (R$)", ticket_medio, "Faturamento bruto / vendas totais"],
                ["--- MÉDIAS MÓVEIS (ÚLTIMOS 3 MESES) ---", "", ""],
                [
                    "Média Mensal de Faturamento (R$)",
                    round(fat_3m / div_meses, 2),
                    f"Base: {div_meses} mês(es) com vendas",
                ],
                [
                    "Média Mensal de Vendas (Qtd)",
                    round(qtd_3m / div_meses, 2),
                    f"Base: {div_meses} mês(es) com vendas",
                ],
                [
                    "Média Diária de Faturamento (R$)",
                    round(fat_90d / dias_ativos, 2),
                    f"Base: últimos {dias_ativos} dia(s)",
                ],
                [
                    "Média Diária de Vendas (Qtd)",
                    round(qtd_90d / dias_ativos, 2),
                    f"Base: últimos {dias_ativos} dia(s)",
                ],
                [
                    "Taxa Média de Adesão (3 meses) (%)",
                    media_adesao_3m,
                    f"Base: {len(adesao_rows)} mês(es) com retenção medida",
                ],
            ]
        )
        return linhas

    # ------------------------------------------------------------------
    # Orquestração de sincronização com retry via dirty flags
    # ------------------------------------------------------------------
    async def sincronizar_pendencias(
        self,
        conn: AsyncConnection,
        redis_client: redis.Redis,
        forcar_tudo: bool = False,
    ) -> None:
        if not self.sheets_client.habilitado:
            return

        if forcar_tudo:
            abas_pendentes = set(TODAS_ABAS_SINCRONIZADAS)
            tx_ids_pendentes: list[int] = []
        else:
            abas_pendentes, tx_ids_pendentes = await coletar_abas_sujas(redis_client)

        if not abas_pendentes:
            return

        await self.capturar_snapshots(conn)

        abas_falhadas: list[str] = []
        tx_ids_falhados: list[int] = []

        for aba in sorted(abas_pendentes):
            try:
                if aba == ABA_LOG_DIAS:
                    linhas = await self._montar_log_dias(conn)
                    await self.sheets_client.substituir_aba(
                        self.settings.GOOGLE_SHEETS_TAB_LOG_DIAS, linhas
                    )
                elif aba == ABA_LOG_MES:
                    linhas = await self._montar_log_mes(conn)
                    await self.sheets_client.substituir_aba(
                        self.settings.GOOGLE_SHEETS_TAB_LOG_MES, linhas
                    )
                elif aba == ABA_CLIENTES:
                    linhas = await self._montar_clientes(conn)
                    await self.sheets_client.substituir_aba(
                        self.settings.GOOGLE_SHEETS_TAB_CLIENTES, linhas
                    )
                elif aba == ABA_METRICAS_TOTAL:
                    linhas = await self._montar_metricas_total(conn)
                    await self.sheets_client.substituir_aba(
                        self.settings.GOOGLE_SHEETS_TAB_METRICAS_TOTAL, linhas
                    )
                elif aba == ABA_TRANSACOES:
                    usar_completo = forcar_tudo or not tx_ids_pendentes
                    linhas_tx = await self._montar_transacoes_linhas(
                        conn, ids=None if usar_completo else tx_ids_pendentes
                    )
                    await self.sheets_client.upsert_transacoes(
                        nome_aba=self.settings.GOOGLE_SHEETS_TAB_TRANSACOES,
                        cabecalho=self.CABECALHO_TRANSACOES,
                        linhas_alteradas=linhas_tx,
                        forcar_completo=usar_completo,
                    )
            except Exception:
                logger.exception("Erro ao sincronizar aba '%s' no Google Sheets.", aba)
                abas_falhadas.append(aba)
                if aba == ABA_TRANSACOES and tx_ids_pendentes:
                    tx_ids_falhados.extend(tx_ids_pendentes)

        if abas_falhadas:
            await marcar_abas_sujas(
                redis_client, abas_falhadas, tx_ids_falhados or None
            )

    async def executar_loop_background(
        self,
        pool: AsyncConnectionPool,
        redis_client: redis.Redis,
        bot: Bot,
    ) -> None:
        del bot  # Reservado caso queira notificar clientes vencidos futuramente
        intervalo = max(10, self.settings.GOOGLE_SHEETS_SYNC_INTERVAL_SECONDS)
        ultimo_check_manutencao = 0.0
        ultima_data_snapshot: date | None = None

        # Sincronização inicial completa no boot
        try:
            async with pool.connection() as conn:
                await self.processar_expiracoes(conn, redis_client)
                await self.capturar_snapshots(conn)
                ultima_data_snapshot = hoje_br()
                if self.sheets_client.habilitado:
                    await self.sincronizar_pendencias(conn, redis_client, forcar_tudo=True)
                    logger.info("Sincronização inicial com Google Sheets concluída.")
                ultimo_check_manutencao = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Falha na sincronização inicial; o loop tentará novamente.")

        while True:
            await asyncio.sleep(intervalo)
            try:
                agora_mono = time.monotonic()
                hoje = hoje_br()

                async with pool.connection() as conn:
                    # A cada 5 min (ou na virada de dia em BRT), expira assinaturas e renova snapshot
                    if (agora_mono - ultimo_check_manutencao >= 300) or (
                        hoje != ultima_data_snapshot
                    ):
                        await self.processar_expiracoes(conn, redis_client)
                        await self.capturar_snapshots(conn)
                        if hoje != ultima_data_snapshot:
                            await marcar_abas_sujas(
                                redis_client,
                                [ABA_LOG_DIAS, ABA_LOG_MES, ABA_METRICAS_TOTAL],
                            )
                        ultima_data_snapshot = hoje
                        ultimo_check_manutencao = agora_mono

                    await self.sincronizar_pendencias(conn, redis_client)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Erro no ciclo do worker Google Sheets / expiração.")