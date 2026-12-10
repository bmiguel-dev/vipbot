"""
Camada de Serviço: Orquestra todas as operações administrativas do bot:
- Métricas de clientes (ativos e vencidos)
- Consulta detalhada de assinante com JOIN em `planos`
- Banimento no banco + remoção do Grupo VIP
- Relatórios de vendas (hoje e ontem)
- Criação de planos (invalidando cache) e alteração de status `ativo`
- Disparo em massa (broadcast) para clientes com status 'vencido'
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
from app.repositories.admin_repo import AdminRepository
from app.repositories.cliente_repo import ClienteRepository
from app.repositories.plano_repo import PlanoRepository
from app.repositories.vendas_repo import VendasRepository
from app.services.catalogo_service import CatalogoService


class AdminService:
    def __init__(
        self,
        settings: Settings,
        admin_repo: AdminRepository,
        cliente_repo: ClienteRepository,
        plano_repo: PlanoRepository,
        vendas_repo: VendasRepository,
        catalogo_service: CatalogoService,
    ) -> None:
        self.settings = settings
        self.admin_repo = admin_repo
        self.cliente_repo = cliente_repo
        self.plano_repo = plano_repo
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
        """
        Atualiza status para 'banido' na tabela `clientes` e tenta remover
        o usuário do Grupo VIP do Telegram.
        Retorna `(encontrado_no_banco, detalhe_acao_grupo)`.
        """
        cliente = await self.cliente_repo.banir_cliente(conn, id_telegram)
        if not cliente:
            return False, "Cliente não encontrado na tabela clientes."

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
        # Invalida o cache para que o novo plano apareça imediatamente no /start
        await self.catalogo_service.invalidar_cache(redis_client)
        return plano

    async def alterar_status_plano(
        self, conn: AsyncConnection, plano_id: int
    ) -> Plano | None:
        """
        Altera o campo booleano `ativo` do plano escolhido (True -> False, ou False -> True
        caso já estivesse desativado).
        Obs.: O cache Redis não é limpo imediatamente de propósito; até o TTL expirar,
        se um cliente clicar no plano inativo, o checkout informará que está fora de ar.
        """
        return await self.plano_repo.alternar_status_plano(conn, plano_id)

    async def enviar_mensagem_vencidos(
        self, conn: AsyncConnection, bot: Bot, texto: str
    ) -> ResultadoBroadcast:
        ids_vencidos = await self.cliente_repo.listar_ids_por_status(conn, "vencido")
        enviados = 0
        falhas = 0

        for user_id in ids_vencidos:
            try:
                # parse_mode=None evita erro de formatação HTML caso o texto tenha '<' ou '>'
                await bot.send_message(chat_id=user_id, text=texto, parse_mode=None)
                enviados += 1
            except TelegramAPIError:
                # Usuário bloqueou o bot, desativou a conta ou nunca iniciou chat privado
                falhas += 1

            # Respeita o limite de rate-limit do Telegram (~20-30 msgs/seg)
            await asyncio.sleep(0.05)

        return ResultadoBroadcast(
            total_destinatarios=len(ids_vencidos),
            enviados=enviados,
            falhas=falhas,
        )