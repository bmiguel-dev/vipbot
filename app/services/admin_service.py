"""
Camada de Serviço: Orquestra as operações administrativas do bot,
incluindo reembolso e sinalização de dirty flags para o Google Sheets.
"""

import asyncio
from decimal import Decimal
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from psycopg import AsyncConnection
import redis.asyncio as redis
from app.core.config import Settings
from app.domain.models import (
    AssinanteDetalhado,
    Plano,
    RelatorioVendas,
    ResultadoBroadcast,
)
from app.infrastructure.redis_client import (
    ABA_CLIENTES,
    ABA_LOG_DIAS,
    ABA_LOG_MES,
    ABA_METRICAS_TOTAL,
    ABA_TRANSACOES,
    marcar_abas_sujas,
)
from app.repositories.admin_repo import AdminRepository
from app.repositories.cliente_repo import ClienteRepository
from app.repositories.plano_repo import PlanoRepository
from app.repositories.transacao_repo import TransacaoRepository
from app.repositories.vendas_repo import VendasRepository
from app.services.catalogo_service import CatalogoService


class AdminService:
    def __init__(
        self,
        settings: Settings,
        redis_client: redis.Redis,
        admin_repo: AdminRepository,
        cliente_repo: ClienteRepository,
        plano_repo: PlanoRepository,
        transacao_repo: TransacaoRepository,
        vendas_repo: VendasRepository,
        catalogo_service: CatalogoService,
    ) -> None:
        self.settings = settings
        self.redis_client = redis_client
        self.admin_repo = admin_repo
        self.cliente_repo = cliente_repo
        self.plano_repo = plano_repo
        self.transacao_repo = transacao_repo
        self.vendas_repo = vendas_repo
        self.catalogo_service = catalogo_service

    async def verificar_admin(self, conn: AsyncConnection, id_telegram: int) -> bool:
        return await self.admin_repo.eh_admin(conn, id_telegram)

    async def contar_ativos(self, conn: AsyncConnection) -> int:
        return await self.cliente_repo.contar_por_status(conn, "ativo")

    async def contar_expirados(self, conn: AsyncConnection) -> int:
        return await self.cliente_repo.contar_por_status(conn, "vencido")

    async def buscar_assinante(
        self, conn: AsyncConnection, id_telegram: int
    ) -> AssinanteDetalhado | None:
        return await self.cliente_repo.buscar_detalhes_por_telegram_id(conn, id_telegram)

    async def banir_cliente(
        self, conn: AsyncConnection, bot: Bot, id_telegram: int
    ) -> tuple[bool, str]:
        cliente = await self.cliente_repo.banir_cliente(conn, id_telegram)
        if not cliente:
            return False, "Cliente não encontrado na tabela clientes."

        await marcar_abas_sujas(
            self.redis_client,
            [ABA_CLIENTES, ABA_LOG_DIAS, ABA_LOG_MES, ABA_METRICAS_TOTAL],
        )

        if self.settings.VIP_GROUP_ID == -1001234567890:
            return True, "Remoção do grupo ignorada (VIP_GROUP_ID ainda está com valor de exemplo)."

        try:
            await bot.ban_chat_member(
                chat_id=self.settings.VIP_GROUP_ID,
                user_id=id_telegram,
            )
            return True, "Usuário banido e removido do Grupo VIP com sucesso."
        except TelegramAPIError as exc:
            return (
                True,
                f"Status atualizado no banco, mas não foi possível remover do grupo ({exc.message}).",
            )

    async def reembolsar_transacao(
        self, conn: AsyncConnection, bot: Bot, codigo: str
    ) -> tuple[bool, str]:
        """
        Marca transação 'resgatado' como 'reembolsado'.
        - Se correspondia ao plano agendado (`proximo_plano_id`), limpa a fila.
        - Caso contrário, se o cliente estava 'ativo' sem renovação na fila, muda para
          'vencido' e o remove do Grupo VIP (sem banimento permanente).
        """
        transacao = await self.transacao_repo.buscar_por_codigo(conn, codigo)
        if not transacao:
            return False, f"Transação {codigo} não encontrada."

        if transacao.status != "resgatado":
            return (
                False,
                f"Apenas transações resgatadas podem ser reembolsadas (status atual: {transacao.status}).",
            )

        remover_do_grupo = False
        acao_cliente = "Nenhuma alteração de acesso necessária."

        async with conn.transaction():
            atualizada = await self.transacao_repo.marcar_como_reembolsada(conn, codigo)
            if not atualizada:
                return False, "Não foi possível atualizar o status da transação."

            cliente = await self.cliente_repo.buscar_por_telegram_id(
                conn, transacao.id_telegram
            )
            if cliente and cliente.status == "ativo":
                if cliente.proximo_plano_id == transacao.plano_id and transacao.eh_renovacao:
                    await self.cliente_repo.limpar_proximo_plano(conn, cliente.id_telegram)
                    acao_cliente = "Renovação agendada removida; acesso atual mantido."
                elif cliente.proximo_plano_id is None:
                    await self.cliente_repo.marcar_como_vencido(conn, cliente.id_telegram)
                    remover_do_grupo = True
                    acao_cliente = "Status do cliente alterado para 'vencido'."

        await marcar_abas_sujas(
            self.redis_client,
            [ABA_CLIENTES, ABA_TRANSACOES, ABA_LOG_DIAS, ABA_LOG_MES, ABA_METRICAS_TOTAL],
            [transacao.id],
        )

        detalhe_grupo = ""
        if remover_do_grupo and self.settings.VIP_GROUP_ID != -1001234567890:
            try:
                await bot.ban_chat_member(
                    chat_id=self.settings.VIP_GROUP_ID,
                    user_id=transacao.id_telegram,
                )
                await bot.unban_chat_member(
                    chat_id=self.settings.VIP_GROUP_ID,
                    user_id=transacao.id_telegram,
                )
                detalhe_grupo = " Removido do Grupo VIP (liberado para nova assinatura futura)."
            except TelegramAPIError as exc:
                detalhe_grupo = f" Falha ao remover do grupo ({exc.message})."

        return True, f"Reembolso registrado! {acao_cliente}{detalhe_grupo}"

    async def obter_vendas_hoje(self, conn: AsyncConnection) -> RelatorioVendas:
        return await self.vendas_repo.obter_relatorio_hoje(conn)

    async def obter_vendas_ontem(self, conn: AsyncConnection) -> int:
        return await self.vendas_repo.obter_vendas_ontem(conn)

    async def listar_todos_planos(self, conn: AsyncConnection) -> list[Plano]:
        return await self.plano_repo.listar_todos(conn)

    async def criar_plano(
        self,
        conn: AsyncConnection,
        redis_client: redis.Redis,
        nome: str,
        duracao_dias: int,
        valor: Decimal,
        descricao: str,
    ) -> Plano:
        plano = await self.plano_repo.criar_plano(
            conn=conn,
            nome=nome,
            duracao_dias=duracao_dias,
            valor=valor,
            descricao=descricao,
        )
        await self.catalogo_service.invalidar_cache(redis_client)
        await marcar_abas_sujas(
            self.redis_client,
            [ABA_LOG_DIAS, ABA_LOG_MES, ABA_METRICAS_TOTAL],
        )
        return plano

    async def alterar_status_plano(
        self, conn: AsyncConnection, plano_id: int
    ) -> Plano | None:
        return await self.plano_repo.alternar_status_plano(conn, plano_id)

    async def enviar_mensagem_vencidos(
        self, conn: AsyncConnection, bot: Bot, texto: str
    ) -> ResultadoBroadcast:
        # Agora envia apenas para ex-assinantes ('vencido'), sem atingir leads 'frio'
        ids_vencidos = await self.cliente_repo.listar_ids_por_status(conn, "vencido")
        enviados = 0
        falhas = 0

        for user_id in ids_vencidos:
            try:
                await bot.send_message(chat_id=user_id, text=texto, parse_mode=None)
                enviados += 1
            except TelegramAPIError:
                falhas += 1

            await asyncio.sleep(0.05)

        return ResultadoBroadcast(
            total_destinatarios=len(ids_vencidos),
            enviados=enviados,
            falhas=falhas,
        )