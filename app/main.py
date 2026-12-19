"""
Ponto de entrada da aplicação FastAPI + aiogram v3 + worker Google Sheets.
"""

import asyncio
from contextlib import asynccontextmanager
import hmac
import logging
import sys
import httpx
from aiogram.types import Update
from fastapi import FastAPI, Header, HTTPException, Request, Response
from app.bot.loader import build_bot_and_dispatcher
from app.bot.notifications import notificar_pagamento_aprovado
from app.core.config import get_settings
from app.domain.exceptions import (
    CodigoJaResgatadoError,
    EmailJaUtilizadoError,
    PagamentoNaoAprovadoError,
    PlanoNaoEncontradoError,
    UsuarioBanidoError,
)
from app.infrastructure.database import create_db_pool
from app.infrastructure.redis_client import create_redis_client
from app.integrations.google_sheets import GoogleSheetsClient
from app.integrations.mercadopago import MercadoPagoGateway
from app.integrations.telegram_gateway import gerar_convite_vip
from app.repositories.admin_repo import AdminRepository
from app.repositories.cliente_repo import ClienteRepository
from app.repositories.plano_repo import PlanoRepository
from app.repositories.transacao_repo import TransacaoRepository
from app.repositories.vendas_repo import VendasRepository
from app.services.admin_service import AdminService
from app.services.assinatura_service import AssinaturaService
from app.services.catalogo_service import CatalogoService
from app.services.sheets_sync_service import SheetsSyncService

logger = logging.getLogger(__name__)

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    # 1. Infraestrutura
    pool = create_db_pool(settings.DATABASE_URL)
    await pool.open()

    redis_client = create_redis_client(settings.REDIS_URL)
    http_client = httpx.AsyncClient(timeout=15.0)

    # 2. Repositórios, integrações e serviços
    admin_repo = AdminRepository()
    plano_repo = PlanoRepository()
    cliente_repo = ClienteRepository()
    transacao_repo = TransacaoRepository()
    vendas_repo = VendasRepository()

    mp_gateway = MercadoPagoGateway(settings=settings, http_client=http_client)
    sheets_client = GoogleSheetsClient(settings=settings)

    catalogo_service = CatalogoService(plano_repo=plano_repo)
    assinatura_service = AssinaturaService(
        settings=settings,
        redis_client=redis_client,
        cliente_repo=cliente_repo,
        plano_repo=plano_repo,
        transacao_repo=transacao_repo,
        vendas_repo=vendas_repo,
        mp_gateway=mp_gateway,
    )
    admin_service = AdminService(
        settings=settings,
        redis_client=redis_client,
        admin_repo=admin_repo,
        cliente_repo=cliente_repo,
        plano_repo=plano_repo,
        transacao_repo=transacao_repo,
        vendas_repo=vendas_repo,
        catalogo_service=catalogo_service,
    )
    sheets_sync_service = SheetsSyncService(
        settings=settings,
        sheets_client=sheets_client,
        cliente_repo=cliente_repo,
        plano_repo=plano_repo,
        transacao_repo=transacao_repo,
    )

    # 3. Bot e Dispatcher
    bot, dp = build_bot_and_dispatcher(
        settings=settings,
        pool=pool,
        redis_client=redis_client,
        catalogo_service=catalogo_service,
        assinatura_service=assinatura_service,
        admin_service=admin_service,
    )

    app.state.settings = settings
    app.state.pool = pool
    app.state.redis = redis_client
    app.state.bot = bot
    app.state.dp = dp
    app.state.assinatura_service = assinatura_service
    app.state.admin_service = admin_service
    app.state.sheets_sync_service = sheets_sync_service
    app.state.mp_gateway = mp_gateway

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

    sheets_task = asyncio.create_task(
        sheets_sync_service.executar_loop_background(pool, redis_client, bot)
    )

    yield

    # 4. Encerramento limpo (Graceful Shutdown)
    for task in (polling_task, sheets_task):
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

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
    expected_secret = request.app.state.settings.WEBHOOK_SECRET
    if (
        not expected_secret
        or not x_telegram_bot_api_secret_token
        or not hmac.compare_digest(
            x_telegram_bot_api_secret_token.encode("utf-8"),
            expected_secret.encode("utf-8"),
        )
    ):
        raise HTTPException(status_code=403, detail="Token de webhook inválido.")
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")
    bot = request.app.state.bot
    dp = request.app.state.dp

    update = Update.model_validate(payload, context={"bot": bot})
    await dp.feed_update(bot=bot, update=update)
    return {"ok": True}


@app.post("/webhook/mercadopago")
async def mercadopago_webhook(
    request: Request,
    x_signature: str | None = Header(default=None),
    x_request_id: str | None = Header(default=None),
) -> Response:
    settings = request.app.state.settings
    mp_gateway = request.app.state.mp_gateway
    assinatura_service = request.app.state.assinatura_service
    admin_service = request.app.state.admin_service
    bot = request.app.state.bot

    data_id_query = request.query_params.get("data.id")
    if not data_id_query:
        return Response(status_code=200)
    
    if not mp_gateway.validar_assinatura_webhook(
        x_signature=x_signature,
        x_request_id=x_request_id,
        data_id_query=data_id_query,
    ):
        raise HTTPException(status_code=401, detail="Assinatura do Mercado Pago inválida.")

    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")

    if not isinstance(payload, dict):
        return Response(status_code=200)

    action = payload.get("action", "")
    data = payload.get("data")
    data_id_body = data.get("id") if isinstance(data, dict) else None

    if data_id_query and data_id_body is not None and str(data_id_body) != data_id_query:
        logger.warning(
            "Webhook MP descartado: data.id divergente (query=%s, body=%s).",
            data_id_query,
            data_id_body,
        )
        return Response(status_code=200)

    payment_id = data_id_query or (str(data_id_body) if data_id_body is not None else None)
    if action not in {"payment.created", "payment.updated"} or not payment_id:
        return Response(status_code=200)

    try:
        status_pgto = await mp_gateway.consultar_pagamento_por_id(payment_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            logger.warning("Pagamento %s não encontrado no Mercado Pago.", payment_id)
            return Response(status_code=200)
        logger.exception("Erro HTTP ao consultar pagamento %s no Mercado Pago.", payment_id)
        return Response(status_code=500)
    except httpx.HTTPError:
        logger.exception("Falha de rede ao consultar pagamento %s no Mercado Pago.", payment_id)
        return Response(status_code=500)

    eh_estorno_total = status_pgto.status_detalhe in {"refunded", "charged_back"}
    eh_reembolso_parcial = not eh_estorno_total and (
        status_pgto.api_status_detail == "partially_refunded"
        or (status_pgto.valor_reembolsado is not None and status_pgto.valor_reembolsado > 0)
    )

    # Estorno total, chargeback ou reembolso parcial -> revoga acesso se já resgatado
    if eh_estorno_total or eh_reembolso_parcial:
        if not status_pgto.external_reference:
            logger.warning(
                "Webhook estorno/parcial MP sem external_reference "
                "(id=%s, status=%s, detail=%s, devolvido=%s).",
                payment_id,
                status_pgto.status_detalhe,
                status_pgto.api_status_detail,
                status_pgto.valor_reembolsado,
            )
            return Response(status_code=200)

        motivo = status_pgto.status_detalhe if eh_estorno_total else "reembolso_parcial"
        try:
            async with request.app.state.pool.connection() as conn:
                ok, detalhe = await admin_service.reembolsar_transacao(
                    conn=conn,
                    bot=bot,
                    codigo=status_pgto.external_reference,
                )
            logger.info(
                "Webhook estorno MP (id=%s, ref=%s, motivo=%s, devolvido=%s, ok=%s): %s",
                payment_id,
                status_pgto.external_reference,
                motivo,
                status_pgto.valor_reembolsado,
                ok,
                detalhe,
            )
            return Response(status_code=200)
        except Exception:
            logger.exception(
                "Erro ao processar estorno do pagamento %s (ref=%s, motivo=%s).",
                payment_id,
                status_pgto.external_reference,
                motivo,
            )
            return Response(status_code=500)

    if not status_pgto.aprovado or not status_pgto.external_reference:
        logger.info(
            "Pagamento %s ignorado (status=%s, ref=%s).",
            payment_id,
            status_pgto.status_detalhe,
            status_pgto.external_reference,
            )
        return Response(status_code=200)

    # Aprovação automática
    try:
        async with request.app.state.pool.connection() as conn:
            resultado, detalhe = await assinatura_service.processar_webhook_pagamento(
                conn=conn,
                status_pgto=status_pgto,
            )
    except CodigoJaResgatadoError:
        logger.info("Pagamento %s já processado anteriormente.", payment_id)
        return Response(status_code=200)
    except (
        EmailJaUtilizadoError,
        UsuarioBanidoError,
        PagamentoNaoAprovadoError,
        PlanoNaoEncontradoError,
    ) as exc:
        logger.warning(
            "Pagamento %s recusado na validação interna (ref=%s): %s",
            payment_id,
            status_pgto.external_reference,
            exc,
        )
        return Response(status_code=200)
    except Exception:
        logger.exception("Erro ao efetivar pagamento %s via webhook.", payment_id)
        return Response(status_code=500)

    logger.info(
        "Webhook MP processado (id=%s, ref=%s, resultado=%s).",
        payment_id,
        status_pgto.external_reference,
        detalhe,
    )

    if resultado:
        link_vip = await gerar_convite_vip(
            bot=bot,
            id_telegram=resultado.id_telegram,
            vip_group_id=settings.VIP_GROUP_ID,
        )
        await notificar_pagamento_aprovado(
            bot=bot,
            resultado=resultado,
            link_convite_vip=link_vip,
        )

    return Response(status_code=200)


@app.get("/health")
async def healthcheck(request: Request) -> dict[str, str]:
    await request.app.state.redis.ping()
    async with request.app.state.pool.connection() as conn:
        await conn.execute("SELECT 1;")
    return {"status": "healthy"}