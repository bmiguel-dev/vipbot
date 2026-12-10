"""
Filtros customizados do aiogram v3.
"""

from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message, TelegramObject
from psycopg import AsyncConnection
from app.services.admin_service import AdminService


class IsAdminFilter(BaseFilter):
    """
    Verifica na tabela `admins` se o remetente do comando/callback possui permissão.
    Recebe `conn` e `admin_service` injetados automaticamente pelo DependencyInjectionMiddleware.
    """

    async def __call__(
        self,
        event: TelegramObject,
        conn: AsyncConnection,
        admin_service: AdminService,
    ) -> bool:
        user = getattr(event, "from_user", None)
        if not user:
            return False

        eh_admin = await admin_service.verificar_admin(conn, user.id)
        if not eh_admin and isinstance(event, Message) and event.text and event.text.startswith("/"):
            await event.answer("⛔ Comando restrito a administradores.")
        elif not eh_admin and isinstance(event, CallbackQuery):
            await event.answer("⛔ Acesso restrito.", show_alert=True)

        return eh_admin