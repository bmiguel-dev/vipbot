"""
Camada de Serviço: Coração do fluxo do cliente VIP.
"""

from datetime import datetime, timedelta, timezone
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from psycopg import AsyncConnection
from app.core.config import Settings
from app.domain.exceptions import (
    CodigoJaResgatadoError,
    EmailJaUtilizadoError,
    PagamentoNaoAprovadoError,
    PlanoNaoEncontradoError,
    UsuarioBanidoError,
)
from app.domain.models import CheckoutInfo, Cliente, ConfirmacaoAssinaturaResult
from app.integrations.mercadopago import MercadoPagoGateway
from app.repositories.cliente_repo import ClienteRepository
from app.repositories.plano_repo import PlanoRepository
from app.repositories.transacao_repo import TransacaoRepository
from app.repositories.vendas_repo import VendasRepository


class AssinaturaService:
    def __init__(
        self,
        settings: Settings,
        cliente_repo: ClienteRepository,
        plano_repo: PlanoRepository,
        transacao_repo: TransacaoRepository,
        vendas_repo: VendasRepository,
        mp_gateway: MercadoPagoGateway,
    ) -> None:
        self.settings = settings
        self.cliente_repo = cliente_repo
        self.plano_repo = plano_repo
        self.transacao_repo = transacao_repo
        self.vendas_repo = vendas_repo
        self.mp_gateway = mp_gateway

    async def registrar_entrada_cliente(
        self, conn: AsyncConnection, id_telegram: int, nome: str
    ) -> Cliente:
        existente = await self.cliente_repo.buscar_por_telegram_id(conn, id_telegram)
        if existente and existente.status == "banido":
            raise UsuarioBanidoError("Acesso bloqueado por violação das regras do grupo.")

        return await self.cliente_repo.criar_ou_atualizar_lead(conn, id_telegram, nome)

    async def iniciar_checkout(
        self, conn: AsyncConnection, id_telegram: int, nome: str, plano_id: int
    ) -> CheckoutInfo:
        plano = await self.plano_repo.buscar_por_id(conn, plano_id)
        if not plano:
            raise PlanoNaoEncontradoError("Este plano está fora de ar no momento.")

        codigo_pgto, link_pgto = await self.mp_gateway.criar_checkout(
            id_telegram=id_telegram,
            nome_cliente=nome,
            plano=plano,
        )

        await self.transacao_repo.criar_transacao_pendente(
            conn=conn,
            codigo=codigo_pgto,
            id_telegram=id_telegram,
            plano_id=plano.id,
            valor=plano.valor,
        )

        return CheckoutInfo(
            codigo_pagamento=codigo_pgto,
            link_pagamento=link_pgto,
            plano=plano,
        )

    async def confirmar_pagamento_e_liberar_vip(
        self,
        conn: AsyncConnection,
        bot: Bot,
        id_telegram: int,
        codigo_pagamento: str,
        simular_falha: bool = False,
    ) -> ConfirmacaoAssinaturaResult:
        transacao = await self.transacao_repo.buscar_por_codigo(conn, codigo_pagamento)
        if not transacao:
            raise PagamentoNaoAprovadoError("Transação não encontrada no sistema.")

        if transacao.status == "resgatado":
            raise CodigoJaResgatadoError("Este pagamento já foi resgatado anteriormente.")

        resultado_mp = await self.mp_gateway.consultar_pagamento(
            codigo_pagamento=codigo_pagamento,
            simular_falha=simular_falha,
        )

        if not resultado_mp.aprovado:
            await self.transacao_repo.marcar_como_recusada(conn, codigo_pagamento)
            raise PagamentoNaoAprovadoError(
                f"Pagamento não confirmado ({resultado_mp.status_detalhe})."
            )

        # Trava antifraude: bloqueia apenas se o e-mail estiver ligado a um usuário banido
        if resultado_mp.email_pagador:
            email_banido = await self.transacao_repo.email_pertence_a_usuario_banido(
                conn, resultado_mp.email_pagador
            )
            if email_banido:
                raise EmailJaUtilizadoError(
                    "Este e-mail de pagamento está vinculado a uma conta banida."
                )

        plano = await self.plano_repo.buscar_por_id_qualquer_status(conn, transacao.plano_id)
        if not plano:
            raise PlanoNaoEncontradoError("Plano vinculado à transação não encontrado.")

        async with conn.transaction():
            await self.transacao_repo.marcar_como_resgatada(
                conn, codigo_pagamento, resultado_mp.email_pagador
            )

            cliente_atual = await self.cliente_repo.buscar_por_telegram_id(conn, id_telegram)
            ja_esta_ativo = (
                cliente_atual is not None
                and cliente_atual.status == "ativo"
                and cliente_atual.data_vencimento is not None
                and cliente_atual.data_vencimento > datetime.now(timezone.utc)
            )

            if ja_esta_ativo:
                cliente_atualizado = await self.cliente_repo.agendar_proximo_plano(
                    conn, id_telegram, plano.id
                )
                nova_validade = cliente_atualizado.data_vencimento
            else:
                cliente_atualizado = await self.cliente_repo.ativar_assinatura(
                    conn, id_telegram, plano.id, plano.duracao_dias
                )
                nova_validade = cliente_atualizado.data_vencimento

            await self.vendas_repo.registrar_venda_aprovada(
                conn=conn,
                nome_plano=plano.nome,
                eh_renovacao=ja_esta_ativo,
            )

        link_vip = await self._gerar_acesso_grupo_vip(bot, id_telegram)

        return ConfirmacaoAssinaturaResult(
            plano_nome=plano.nome,
            nova_data_vencimento=nova_validade,
            agendado_como_proximo=ja_esta_ativo,
            link_convite_vip=link_vip,
        )

    async def _gerar_acesso_grupo_vip(self, bot: Bot, id_telegram: int) -> str:
        if self.settings.VIP_GROUP_ID == -1001234567890:
            return "https://t.me/+EXEMPLO_LINK_CONVITE_VIP_UNICO"

        try:
            await bot.unban_chat_member(
                chat_id=self.settings.VIP_GROUP_ID,
                user_id=id_telegram,
                only_if_banned=True,
            )
            convite = await bot.create_chat_invite_link(
                chat_id=self.settings.VIP_GROUP_ID,
                name=f"VIP-{id_telegram}",
                member_limit=1,
                expire_date=datetime.now(timezone.utc) + timedelta(hours=24),
            )
            return convite.invite_link
        except TelegramAPIError as exc:
            return f"https://t.me/erro_permissao_bot_admin ({exc.message})"