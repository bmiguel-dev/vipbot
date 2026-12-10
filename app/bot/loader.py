"""
Inicializa e conecta os componentes principais do aiogram v3:
- Bot (com ParseMode.HTML padrão)
- Dispatcher (com RedisStorage para persistência de estados)
- Middlewares globais (Idempotência + Injeção de Dependências)
- Routers de domínio (`cliente_router` e `admin_router`)
"""

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.redis import RedisStorage
from psycopg_pool import AsyncConnectionPool
import redis.asyncio as redis
from app.bot.handlers.admin import router as admin_router
from app.bot.handlers.cliente import router as cliente_router
from app.bot.middlewares import DependencyInjectionMiddleware, IdempotencyMiddleware
from app.core.config import Settings
from app.services.admin_service import AdminService
from app.services.assinatura_service import AssinaturaService
from app.services.catalogo_service import CatalogoService


def build_bot_and_dispatcher(
    settings: Settings,
    pool: AsyncConnectionPool,
    redis_client: redis.Redis,
    catalogo_service: CatalogoService,
    assinatura_service: AssinaturaService,
    admin_service: AdminService,
) -> tuple[Bot, Dispatcher]:
    bot = Bot(
        token=settings.BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    storage = RedisStorage(redis=redis_client)
    dp = Dispatcher(storage=storage)

    dp.update.outer_middleware(IdempotencyMiddleware(redis_client))
    dp.update.outer_middleware(
        DependencyInjectionMiddleware(
            pool=pool,
            redis_client=redis_client,
            catalogo_service=catalogo_service,
            assinatura_service=assinatura_service,
            admin_service=admin_service,
        )
    )

    dp.include_router(cliente_router)
    dp.include_router(admin_router)

    return bot, dp