"""
Handlers do Fluxo do Cliente (Passos 1 a 6):
1. Cliente inicia conversa (`/start`) e entra como lead 'frio'.
2. Bot saúda pelo nome capturado e apresenta os planos ativos.
3. Cliente escolhe o plano desejado.
4. Bot exibe resumo do plano + link do Mercado Pago + botão Voltar.
5. Bot valida o pagamento (ou informa motivo detalhado caso tenha dado errado).
6. Bot parabeniza e entrega o acesso exclusivo ao Grupo VIP.
"""

import html
from aiogram import Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, Message
from psycopg import AsyncConnection
import redis.asyncio as redis
from app.bot.keyboards.cliente_kb import (
    PagamentoCallback,
    PlanoCallback,
    teclado_checkout,
    teclado_escolha_planos,
)
from app.bot.notifications import montar_mensagem_pagamento_aprovado
from app.core.config import get_settings
from app.domain.exceptions import (
    CodigoJaResgatadoError,
    EmailJaUtilizadoError,
    PagamentoNaoAprovadoError,
    PlanoNaoEncontradoError,
    UsuarioBanidoError,
)
from app.integrations.telegram_gateway import gerar_convite_vip
from app.services.assinatura_service import AssinaturaService
from app.services.catalogo_service import CatalogoService

router = Router(name="fluxo_cliente")


def _montar_texto_boas_vindas(nome_usuario: str, planos: list) -> str:
    nome_seguro = html.escape(nome_usuario)
    linhas_planos = []
    for p in planos:
        valor_fmt = f"R$ {p.valor:.2f}".replace(".", ",")
        linhas_planos.append(
            f"• <b>{html.escape(p.nome)} ({p.duracao_dias} dias)</b> — <b>{valor_fmt}</b>\n"
            f"  <i>{html.escape(p.descricao)}</i>"
        )

    catalogo_texto = "\n\n".join(linhas_planos)
    return (
        f"Olá, <b>{nome_seguro}</b>! Seja muito bem-vindo(a) ao nosso atendimento VIP.\n\n"
        f"Escolha abaixo o plano ideal para liberar seu acesso imediato ao grupo exclusivo:\n\n"
        f"{catalogo_texto}"
    )


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    conn: AsyncConnection,
    redis: redis.Redis,
    catalogo_service: CatalogoService,
    assinatura_service: AssinaturaService,
) -> None:
    if not message.from_user:
        return

    id_telegram = message.from_user.id
    nome_usuario = message.from_user.first_name or "Visitante"

    try:
        await assinatura_service.registrar_entrada_cliente(conn, id_telegram, nome_usuario)
    except UsuarioBanidoError:
        await message.answer(
            "🚫 <b>Acesso bloqueado.</b>\n"
            "Sua conta encontra-se suspensa e não pode realizar novas assinaturas."
        )
        return

    planos = await catalogo_service.obter_planos_ativos(conn, redis)
    if not planos:
        await message.answer("⚠️ Nenhum plano disponível no momento. Tente novamente em instantes.")
        return

    texto = _montar_texto_boas_vindas(nome_usuario, planos)
    await message.answer(texto, reply_markup=teclado_escolha_planos(planos))


@router.callback_query(PlanoCallback.filter(F.acao == "selecionar"))
async def selecionar_plano(
    callback: CallbackQuery,
    callback_data: PlanoCallback,
    conn: AsyncConnection,
    assinatura_service: AssinaturaService,
) -> None:
    await callback.answer()
    if not callback.from_user or not callback.message:
        return

    id_telegram = callback.from_user.id
    nome_usuario = callback.from_user.first_name or "Cliente"

    try:
        checkout = await assinatura_service.iniciar_checkout(
            conn=conn,
            id_telegram=id_telegram,
            nome=nome_usuario,
            plano_id=callback_data.plano_id,
        )
    except PlanoNaoEncontradoError as exc:
        await callback.message.edit_text(f"⚠️ {html.escape(str(exc))}")
        return

    valor_fmt = f"R$ {checkout.plano.valor:.2f}".replace(".", ",")
    settings = get_settings()

    texto_checkout = (
        f"🛒 <b>Resumo da sua assinatura</b>\n\n"
        f"• <b>Plano escolhido:</b> {html.escape(checkout.plano.nome)}\n"
        f"• <b>Duração:</b> {checkout.plano.duracao_dias} dias\n"
        f"• <b>Valor:</b> {valor_fmt}\n"
        f"• <b>Código da transação:</b> <code>{checkout.codigo_pagamento}</code>\n\n"
        f"Clique em <b>Pagar no Mercado Pago</b> para concluir. Assim que finalizar, "
        f"toque em <b>Já paguei! Liberar meu acesso</b>.\n\n"
        f"<i>Escolheu o plano errado? Use o botão Voltar abaixo.</i>"
    )

    await callback.message.edit_text(
        texto_checkout,
        reply_markup=teclado_checkout(
            link_pagamento=checkout.link_pagamento,
            codigo_pagamento=checkout.codigo_pagamento,
            modo_simulacao=settings.is_mp_mock_mode,
        ),
    )


@router.callback_query(PlanoCallback.filter(F.acao == "voltar"))
async def voltar_para_planos(
    callback: CallbackQuery,
    conn: AsyncConnection,
    redis: redis.Redis,
    catalogo_service: CatalogoService,
) -> None:
    await callback.answer("Voltando aos planos...")
    if not callback.from_user or not callback.message:
        return

    nome_usuario = callback.from_user.first_name or "Visitante"
    planos = await catalogo_service.obter_planos_ativos(conn, redis)
    texto = _montar_texto_boas_vindas(nome_usuario, planos)

    await callback.message.edit_text(texto, reply_markup=teclado_escolha_planos(planos))


@router.callback_query(PagamentoCallback.filter(F.acao.in_({"verificar", "simular_erro"})))
async def verificar_pagamento(
    callback: CallbackQuery,
    callback_data: PagamentoCallback,
    bot: Bot,
    conn: AsyncConnection,
    assinatura_service: AssinaturaService,
) -> None:
    await callback.answer("Consultando status do pagamento...")
    if not callback.from_user or not callback.message:
        return

    id_telegram = callback.from_user.id
    nome_usuario = callback.from_user.first_name or "Assinante"
    simular_falha = callback_data.acao == "simular_erro"

    try:
        resultado = await assinatura_service.confirmar_pagamento_e_liberar_vip(
            conn=conn,
            id_telegram=id_telegram,
            codigo_pagamento=callback_data.codigo,
            simular_falha=simular_falha,
        )
    except UsuarioBanidoError:
        await callback.message.answer(
            "🚫 <b>Acesso bloqueado.</b>\n"
            "Sua conta encontra-se suspensa e não pode ativar assinaturas."
        )
        return
    except CodigoJaResgatadoError:
        await callback.message.answer(
            "⚠️ <b>Este código de pagamento já foi resgatado.</b>\n"
            "Cada comprovante PIX/Mercado Pago pode ser utilizado apenas uma vez."
        )
        return
    except EmailJaUtilizadoError:
        await callback.message.answer(
            "🚫 <b>E-mail bloqueado.</b>\n"
            "Este e-mail de pagamento está vinculado a uma conta banida."
        )
        return
    except PlanoNaoEncontradoError as exc:
        await callback.message.answer(f"⚠️ {html.escape(str(exc))}")
        return
    except PagamentoNaoAprovadoError as exc:
        await callback.message.answer(
            f"❌ <b>Não foi possível confirmar seu pagamento!</b>\n\n"
            f"<b>Motivo:</b> {html.escape(str(exc))}\n\n"
            f"Se você acabou de pagar via PIX, aguarde alguns segundos e clique novamente "
            f"em <b>Já paguei! Liberar meu acesso</b>, ou gere uma nova cobrança pelo comando /start."
        )
        return

    link_vip = await gerar_convite_vip(
        bot=bot,
        id_telegram=resultado.id_telegram,
        vip_group_id=get_settings().VIP_GROUP_ID,
    )
    texto_sucesso, reply_markup = montar_mensagem_pagamento_aprovado(
        resultado=resultado,
        link_convite_vip=link_vip,
        nome_usuario=nome_usuario,
        via_webhook=False,
    )

    await callback.message.edit_text(texto_sucesso, reply_markup=reply_markup)