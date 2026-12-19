"""
Camada de Serviço: Regras de negócio da assinatura VIP.
Não conhece interface de bot, HTML ou API de grupos do Telegram.
"""

from datetime import datetime, timezone
from typing import Optional
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
import redis.asyncio as redis
from app.core.config import Settings
from app.domain.exceptions import (
    CodigoJaResgatadoError,
    EmailJaUtilizadoError,
    PagamentoNaoAprovadoError,
    PlanoNaoEncontradoError,
    UsuarioBanidoError,
)
from app.domain.models import CheckoutInfo, Cliente, ConfirmacaoAssinaturaResult, Transacao
from app.infrastructure.redis_client import (
    ABA_CLIENTES,
    ABA_LOG_DIAS,
    ABA_LOG_MES,
    ABA_METRICAS_TOTAL,
    ABA_TRANSACOES,
    marcar_abas_sujas,
)
from app.integrations.mercadopago import MercadoPagoGateway, StatusPagamentoMP
from app.repositories.cliente_repo import ClienteRepository
from app.repositories.plano_repo import PlanoRepository
from app.repositories.transacao_repo import TransacaoRepository
from app.repositories.vendas_repo import VendasRepository


class AssinaturaService:
    def __init__(
        self,
        settings: Settings,
        redis_client: redis.Redis,
        cliente_repo: ClienteRepository,
        plano_repo: PlanoRepository,
        transacao_repo: TransacaoRepository,
        vendas_repo: VendasRepository,
        mp_gateway: MercadoPagoGateway,
    ) -> None:
        self.settings = settings
        self.redis_client = redis_client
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

        cliente, inserido = await self.cliente_repo.criar_ou_atualizar_lead(
            conn, id_telegram, nome
        )
        if inserido:
            await marcar_abas_sujas(
                self.redis_client,
                [ABA_CLIENTES, ABA_LOG_DIAS, ABA_LOG_MES, ABA_METRICAS_TOTAL],
            )
        elif existente and existente.nome != nome:
            await marcar_abas_sujas(self.redis_client, [ABA_CLIENTES])

        return cliente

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

        transacao = await self.transacao_repo.criar_transacao_pendente(
            conn=conn,
            codigo=codigo_pgto,
            id_telegram=id_telegram,
            plano_id=plano.id,
            valor=plano.valor,
        )
        await marcar_abas_sujas(self.redis_client, [ABA_TRANSACOES], [transacao.id])

        return CheckoutInfo(
            codigo_pagamento=codigo_pgto,
            link_pagamento=link_pgto,
            plano=plano,
        )

    async def confirmar_pagamento_e_liberar_vip(
        self,
        conn: AsyncConnection,
        id_telegram: int,
        codigo_pagamento: str,
        simular_falha: bool = False,
    ) -> ConfirmacaoAssinaturaResult:
        transacao = await self.transacao_repo.buscar_por_codigo(conn, codigo_pagamento)
        if not transacao:
            raise PagamentoNaoAprovadoError("Transação não encontrada no sistema.")

        if transacao.id_telegram != id_telegram:
            raise PagamentoNaoAprovadoError("Esta transação pertence a outra conta.")

        self._validar_status_nao_finalizado(transacao)

        resultado_mp = await self.mp_gateway.consultar_pagamento(
            codigo_pagamento=codigo_pagamento,
            simular_falha=simular_falha,
            valor_esperado=transacao.valor,
        )

        if not resultado_mp.aprovado:
            await self.transacao_repo.marcar_como_recusada(conn, codigo_pagamento)
            await marcar_abas_sujas(self.redis_client, [ABA_TRANSACOES], [transacao.id])
            raise PagamentoNaoAprovadoError(
                f"Pagamento não confirmado ({resultado_mp.status_detalhe})."
            )

        return await self._efetivar_assinatura_aprovada(
            conn=conn,
            codigo_pagamento=codigo_pagamento,
            resultado_mp=resultado_mp,
        )
    
    async def processar_webhook_pagamento(
        self,
        conn: AsyncConnection,
        status_pgto: StatusPagamentoMP,
    ) -> tuple[Optional[ConfirmacaoAssinaturaResult], str]:
        """
        Processa aprovação recebida via webhook.
        Retorna `(resultado_ou_none, detalhe_log)`.
        """
        codigo = status_pgto.external_reference
        if not status_pgto.aprovado or not codigo:
            return None, "ignorada"

        transacao = await self.transacao_repo.buscar_por_codigo(conn, codigo)
        if not transacao:
            return None, f"transacao_inexistente ({codigo})"

        if transacao.status in {"resgatado", "reembolsado"}:
            return None, f"duplicada ({transacao.status})"

        resultado = await self._efetivar_assinatura_aprovada(
            conn=conn,
            codigo_pagamento=codigo,
            resultado_mp=status_pgto,
        )
        return resultado, "aprovada"

    @staticmethod
    def _validar_status_nao_finalizado(transacao: Transacao) -> None:
        if transacao.status == "resgatado":
            raise CodigoJaResgatadoError("Este pagamento já foi resgatado anteriormente.")
        if transacao.status == "reembolsado":
            raise PagamentoNaoAprovadoError(
                "Este pagamento foi reembolsado e não pode mais liberar acesso."
            )

    def _validar_dados_pagamento(
        self, transacao: Transacao, resultado_mp: StatusPagamentoMP
    ) -> None:
        # No webhook em modo simulador não há valor no payload mockado
        if self.settings.is_mp_mock_mode and resultado_mp.valor_pago is None:
            return

        if (
            not resultado_mp.external_reference
            or resultado_mp.external_reference != transacao.codigo
        ):
            raise PagamentoNaoAprovadoError(
                "Referência do pagamento não confere com a transação."
            )

        if not resultado_mp.moeda or resultado_mp.moeda.upper() != "BRL":
            raise PagamentoNaoAprovadoError(
                f"Moeda do pagamento inválida ({resultado_mp.moeda})."
            )

        if resultado_mp.valor_pago is None or resultado_mp.valor_pago != transacao.valor:
            raise PagamentoNaoAprovadoError(
                "Valor pago não confere com o valor registrado para este plano."
            )

    async def _efetivar_assinatura_aprovada(
        self,
        conn: AsyncConnection,
        codigo_pagamento: str,
        resultado_mp: StatusPagamentoMP,
    ) -> ConfirmacaoAssinaturaResult:
        async with conn.transaction():
            transacao = await self.transacao_repo.bloquear_por_codigo(conn, codigo_pagamento)
            if not transacao:
                raise PagamentoNaoAprovadoError("Transação não encontrada no sistema.")

            self._validar_status_nao_finalizado(transacao)
            self._validar_dados_pagamento(transacao, resultado_mp)

            cliente_atual = await self.cliente_repo.buscar_por_telegram_id(
                conn, transacao.id_telegram
            )
            if not cliente_atual:
                raise PagamentoNaoAprovadoError(
                    "Cliente vinculado à transação não encontrado."
                )
            if cliente_atual.status == "banido":
                raise UsuarioBanidoError(
                    "Acesso bloqueado por violação das regras do grupo."
                )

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

            ja_comprou_antes = await self.transacao_repo.cliente_ja_comprou_antes(
                conn, transacao.id_telegram
            )
            ja_esta_ativo = (
                cliente_atual.status == "ativo"
                and cliente_atual.data_vencimento is not None
                and cliente_atual.data_vencimento > datetime.now(timezone.utc)
            )

            try:
                atualizada = await self.transacao_repo.marcar_como_resgatada(
                    conn=conn,
                    codigo=codigo_pagamento,
                    email=resultado_mp.email_pagador,
                    mp_payment_id=resultado_mp.payment_id,
                    eh_renovacao=ja_esta_ativo,
                    eh_primeira_compra=not ja_comprou_antes,
                )
            except UniqueViolation:
                raise CodigoJaResgatadoError(
                    "Este ID de pagamento do Mercado Pago já foi utilizado."
                )

            if not atualizada:
                raise CodigoJaResgatadoError("Este pagamento já foi processado.")

            if ja_esta_ativo:
                cliente_atualizado = await self.cliente_repo.agendar_proximo_plano(
                    conn, transacao.id_telegram, plano.id
                )
            else:
                cliente_atualizado = await self.cliente_repo.ativar_assinatura(
                    conn, transacao.id_telegram, plano.id, plano.duracao_dias
                )

            if not cliente_atualizado or not cliente_atualizado.data_vencimento:
                raise PagamentoNaoAprovadoError(
                    "Não foi possível atualizar a data de vencimento da assinatura."
                )

            await self.vendas_repo.registrar_venda_aprovada(
                conn=conn,
                nome_plano=plano.nome,
                eh_renovacao=ja_esta_ativo,
            )

            tx_id = transacao.id
            id_telegram_dono = transacao.id_telegram
            nova_validade = cliente_atualizado.data_vencimento

        await marcar_abas_sujas(
            self.redis_client,
            [ABA_CLIENTES, ABA_TRANSACOES, ABA_LOG_DIAS, ABA_LOG_MES, ABA_METRICAS_TOTAL],
            [tx_id],
        )

        return ConfirmacaoAssinaturaResult(
            id_telegram=id_telegram_dono,
            plano_nome=plano.nome,
            nova_data_vencimento=nova_validade,
            agendado_como_proximo=ja_esta_ativo,
        )