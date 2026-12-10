"""
Teclados Inline e Factories de CallbackData tipadas (Pydantic) para o fluxo do cliente.
"""

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from app.domain.models import Plano


class PlanoCallback(CallbackData, prefix="plano"):
    acao: str       # "selecionar" ou "voltar"
    plano_id: int   # ID do plano no PostgreSQL (0 quando acao="voltar")


class PagamentoCallback(CallbackData, prefix="pgto"):
    acao: str       # "verificar" ou "simular_erro"
    codigo: str     # Código da transação gerado no checkout


def teclado_escolha_planos(planos: list[Plano]) -> InlineKeyboardMarkup:
    """Monta um botão inline para cada plano ativo (Mensal, Semestral, Anual)."""
    builder = InlineKeyboardBuilder()
    for plano in planos:
        valor_fmt = f"R$ {plano.valor:.2f}".replace(".", ",")
        builder.button(
            text=f"💎 {plano.nome} — {valor_fmt}",
            callback_data=PlanoCallback(acao="selecionar", plano_id=plano.id),
        )
    # 1 botão por linha para leitura limpa no celular
    builder.adjust(1)
    return builder.as_markup()


def teclado_checkout(
    link_pagamento: str, codigo_pagamento: str, modo_simulacao: bool = False
) -> InlineKeyboardMarkup:
    """
    Exibe:
    - Link direto para o Mercado Pago
    - Botão de confirmação/verificação do pagamento
    - Botão de simular falha (visível apenas enquanto usar token de exemplo)
    - Botão 'Voltar' caso o usuário tenha escolhido o plano errado
    """
   
    builder = InlineKeyboardBuilder()

    # Botão externo abrindo o link do Mercado Pago
    builder.row(
        InlineKeyboardButton(
            text="💳 Pagar no Mercado Pago",
            url=link_pagamento,
        )
    )

    # Botão para verificar se o pagamento foi aprovado
    builder.row(
        InlineKeyboardButton(
            text="✅ Já paguei! Liberar meu acesso",
            callback_data=PagamentoCallback(acao="verificar", codigo=codigo_pagamento).pack(),
        )
    )

    # Botão auxiliar para testar o fluxo de erro (passo 5) sem precisar de conta MP
    if modo_simulacao:
        builder.row(
            InlineKeyboardButton(
                text="⚠️ Simular Falha no Pagamento (Teste)",
                callback_data=PagamentoCallback(
                    acao="simular_erro", codigo=codigo_pagamento
                ).pack(),
            )
        )

    # Passo 4: Opção de voltar caso tenha escolhido o plano errado
    builder.row(
        InlineKeyboardButton(
            text="⬅️ Voltar e escolher outro plano",
            callback_data=PlanoCallback(acao="voltar", plano_id=0).pack(),
        )
    )

    return builder.as_markup()


def teclado_acesso_vip(link_convite: str) -> InlineKeyboardMarkup:
    """Botão final entregando o link único de entrada no Grupo VIP."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🚀 Entrar no Grupo VIP Agora",
                    url=link_convite,
                )
            ]
        ]
    )