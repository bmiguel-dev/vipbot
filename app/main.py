"""
Ponto de entrada da aplicação FastAPI + aiogram v3.
"""
import sys
import asyncio
from contextlib import asynccontextmanager
import httpx
from aiogram.types import Update
from fastapi import FastAPI, Header, HTTPException, Request, Response
from app.bot.loader import build_bot_and_dispatcher
from app.core.config import get_settings
from app.infrastructure.database import create_db_pool
from app.infrastructure.redis_client import create_redis_client
from app.integrations.mercadopago import MercadoPagoGateway
from app.repositories.admin_repo import AdminRepository
from app.repositories.cliente_repo import ClienteRepository
from app.repositories.plano_repo import PlanoRepository
from app.repositories.transacao_repo import TransacaoRepository
from app.repositories.vendas_repo import VendasRepository
from app.services.admin_service import AdminService
from app.services.assinatura_service import AssinaturaService
from app.services.catalogo_service import CatalogoService

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    # 1. Inicializa infraestrutura (Postgres, Redis e HTTP Client)
    pool = create_db_pool(settings.DATABASE_URL)
    await pool.open()

    redis_client = create_redis_client(settings.REDIS_URL)
    http_client = httpx.AsyncClient(timeout=15.0)

    # 2. Instancia Repositórios, Gateways e Serviços
    admin_repo = AdminRepository()
    plano_repo = PlanoRepository()
    cliente_repo = ClienteRepository()
    transacao_repo = TransacaoRepository()
    vendas_repo = VendasRepository()

    mp_gateway = MercadoPagoGateway(settings=settings, http_client=http_client)
    catalogo_service = CatalogoService(plano_repo=plano_repo)
    assinatura_service = AssinaturaService(
        settings=settings,
        cliente_repo=cliente_repo,
        plano_repo=plano_repo,
        transacao_repo=transacao_repo,
        vendas_repo=vendas_repo,
        mp_gateway=mp_gateway,
    )
    admin_service = AdminService(
        settings=settings,
        admin_repo=admin_repo,
        cliente_repo=cliente_repo,
        plano_repo=plano_repo,
        vendas_repo=vendas_repo,
        catalogo_service=catalogo_service,
    )

    # 3. Monta Bot e Dispatcher
    bot, dp = build_bot_and_dispatcher(
        settings=settings,
        pool=pool,
        redis_client=redis_client,
        catalogo_service=catalogo_service,
        assinatura_service=assinatura_service,
        admin_service=admin_service,
    )

    app.state.pool = pool
    app.state.redis = redis_client
    app.state.bot = bot
    app.state.dp = dp
    app.state.assinatura_service = assinatura_service
    app.state.admin_service = admin_service

    polling_task = None

    if settings.ENVIRONMENT == "production" and settings.WEBHOOK_URL:
        await bot.set_webhook(
            url=settings.WEBHOOK_URL,
            secret_token=settings.WEBHOOK_SECRET,
            drop_pending_updates=True,
        )
    else:
        await bot.delete_webhook(drop_pending_updates=True)
        polling_task = asyncio.create_task(dp.start_polling(bot))

    yield

    # 4. Encerramento limpo (Graceful Shutdown)
    if polling_task:
        polling_task.cancel()
    await bot.session.close()
    await http_client.aclose()
    await pool.close()
    await redis_client.aclose()


app = FastAPI(title="Telegram VIP Bot API", lifespan=lifespan)


@app.post("/webhook/telegram")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, bool]:
    settings = get_settings()
    if x_telegram_bot_api_secret_token != settings.WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Token de webhook inválido.")

    payload = await request.json()
    bot = request.app.state.bot
    dp = request.app.state.dp

    update = Update.model_validate(payload, context={"bot": bot})
    await dp.feed_update(bot=bot, update=update)
    return {"ok": True}


@app.post("/webhook/mercadopago")
async def mercadopago_webhook(request: Request) -> Response:
    payload = await request.json()
    action = payload.get("action", "")
    data_id = payload.get("data", {}).get("id")

    if action in {"payment.created", "payment.updated"} and data_id:
        pass

    return Response(status_code=200)


@app.get("/health")
async def healthcheck(request: Request) -> dict[str, str]:
    await request.app.state.redis.ping()
    async with request.app.state.pool.connection() as conn:
        await conn.execute("SELECT 1;")
    return {"status": "healthy"}