"""
Camada de Integração: Operações de acesso ao Grupo VIP no Telegram.
"""

from datetime import datetime, timedelta, timezone
import logging
from typing import Optional
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError

logger = logging.getLogger(__name__)

_PLACEHOLDER_GROUP_ID = -1001234567890


async def gerar_convite_vip(
    bot: Bot,
    id_telegram: int,
    vip_group_id: int,
) -> Optional[str]:
    """
    Remove eventual banimento temporário e gera convite de uso único (24h).
    Retorna `None` se o bot não tiver permissão no grupo.
    """
    if vip_group_id == _PLACEHOLDER_GROUP_ID:
        return "https://t.me/+EXEMPLO_LINK_CONVITE_VIP_UNICO"

    try:
        await bot.unban_chat_member(
            chat_id=vip_group_id,
            user_id=id_telegram,
            only_if_banned=True,
        )
        convite = await bot.create_chat_invite_link(
            chat_id=vip_group_id,
            name=f"VIP-{id_telegram}",
            member_limit=1,
            expire_date=datetime.now(timezone.utc) + timedelta(hours=24),
        )
        return convite.invite_link
    except TelegramAPIError as exc:
        logger.error(
            "Falha ao gerar convite VIP para usuário %s no grupo %s: %s",
            id_telegram,
            vip_group_id,
            exc.message,
        )
        return None