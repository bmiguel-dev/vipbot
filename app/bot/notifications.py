"""
Camada de Apresentação/Bot: Formatação e envio de notificações no Telegram.
"""

import html
import logging
from typing import Optional
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup
from app.bot.keyboards.cliente_kb import teclado_acesso_vip
from app.core.timezone import formatar_dt_br_texto
from app.domain.models import ConfirmacaoAssinaturaResult

logger = logging.getLogger(__name__)


def montar_mensagem_pagamento_aprovado(
    resultado: ConfirmacaoAssinaturaResult,
    link_convite_vip: Optional[str],
    nome_usuario: Optional[str] = None,
    via_webhook: bool = False,
) -> tuple[str, Optional[InlineKeyboardMarkup]]:
    """
    Monta `(texto_html, reply_markup)` para confirmação de pagamento aprovado.
    Espera `nome_usuario` sem `html.escape` prévio para evitar escape duplo.
    """
    plano_seguro = html.escape(resultado.plano_nome)
    validade_fmt = formatar_dt_br_texto(resultado.nova_data_vencimento)
    reply_markup = teclado_acesso_vip(link_convite_vip) if link_convite_vip else None

    if resultado.agendado_como_proximo:
        saudacao = (
            f"Parabéns, {html.escape(nome_usuario)}! Renovação antecipada confirmada!"
            if nome_usuario
            else "Renovação antecipada confirmada!"
        )
        texto = (
            f"🎉 <b>{saudacao}</b>\n\n"
            f"Como você já possui uma assinatura ativa, seu novo plano "
            f"<b>{plano_seguro}</b> ficou salvo como <b>próximo plano</b> "
            f"e será ativado automaticamente após <b>{validade_fmt}</b>."
        )
        if link_convite_vip:
            texto += "\n\nSeu link exclusivo de acesso ao Grupo VIP continua disponível abaixo:"
        return texto, reply_markup

    if via_webhook:
        titulo = "Seu pagamento foi aprovado automaticamente!"
    elif nome_usuario:
        titulo = f"Parabéns, {html.escape(nome_usuario)}! Seu pagamento foi aprovado!"
    else:
        titulo = "Seu pagamento foi aprovado!"

    texto = (
        f"🎉 <b>{titulo}</b>\n\n"
        f"✅ <b>Plano ativado:</b> {plano_seguro}\n"
        f"📅 <b>Válido até:</b> {validade_fmt}\n\n"
    )
    if link_convite_vip:
        texto += (
            "Toque no botão abaixo para entrar no <b>Grupo VIP</b>. "
            "<i>Atenção: o link é pessoal e válido para apenas 1 entrada.</i>"
        )
    else:
        texto += (
            "⚠️ Sua assinatura já está ativa, mas houve uma falha temporária ao gerar "
            "seu link de convite. Entre em contato com o suporte para receber o acesso."
        )
    return texto, reply_markup


async def notificar_pagamento_aprovado(
    bot: Bot,
    resultado: ConfirmacaoAssinaturaResult,
    link_convite_vip: Optional[str],
) -> bool:
    """Envia a confirmação de pagamento aprovado diretamente ao cliente."""
    texto, reply_markup = montar_mensagem_pagamento_aprovado(
        resultado=resultado,
        link_convite_vip=link_convite_vip,
        via_webhook=True,
    )
    try:
        await bot.send_message(
            chat_id=resultado.id_telegram,
            text=texto,
            reply_markup=reply_markup,
        )
        return True
    except TelegramAPIError as exc:
        logger.warning(
            "Assinatura ativada, mas falhou notificação no Telegram (%s): %s",
            resultado.id_telegram,
            exc.message,
        )
        return False