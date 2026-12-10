"""
Teclados Inline e Callbacks para o fluxo administrativo.
"""

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


class AdminCallback(CallbackData, prefix="adm"):
    acao: str  # "cancelar"


def teclado_cancelar_admin() -> InlineKeyboardMarkup:
    """Botão inline para cancelar operações multi-etapa (/criar_plano e /status_plano)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="❌ Cancelar",
                    callback_data=AdminCallback(acao="cancelar").pack(),
                )
            ]
        ]
    )