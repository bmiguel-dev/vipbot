"""
Middlewares do aiogram v3:
1. IdempotencyMiddleware: Ignora reenvios duplicados do Telegram usando Redis.
2. DependencyInjectionMiddleware: Abre uma conexão do pool `psycopg3` por evento
   e injeta automaticamente nos handlers e filtros.
"""

from typing import Any, Awaitable, Callable, Dict
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, Update
from psycopg_pool import AsyncConnectionPool
import redis.asyncio as redis
from app.infrastructure.redis_client import registrar_update_idempotente
from app.services.admin_service import AdminService
from app.services.assinatura_service import AssinaturaService
from app.services.catalogo_service import CatalogoService


class IdempotencyMiddleware(BaseMiddleware):
    def __init__(self, redis_client: redis.Redis) -> None:
        self.redis_client = redis_client

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        if isinstance(event, Update):
            is_novo = await registrar_update_idempotente(self.redis_client, event.update_id)
            if not is_novo:
                return None
        return await handler(event, data)


class DependencyInjectionMiddleware(BaseMiddleware):
    def __init__(
        self,
        pool: AsyncConnectionPool,
        redis_client: redis.Redis,
        catalogo_service: CatalogoService,
        assinatura_service: AssinaturaService,
        admin_service: AdminService,
    ) -> None:
        self.pool = pool
        self.redis_client = redis_client
        self.catalogo_service = catalogo_service
        self.assinatura_service = assinatura_service
        self.admin_service = admin_service

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        async with self.pool.connection() as conn:
            data["conn"] = conn
            data["redis"] = self.redis_client
            data["catalogo_service"] = self.catalogo_service
            data["assinatura_service"] = self.assinatura_service
            data["admin_service"] = self.admin_service
            return await handler(event, data)