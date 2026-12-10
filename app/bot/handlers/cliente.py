"""
Handlers do Fluxo do Cliente (Passos 1 a 6):
1. Cliente inicia conversa (`/start`).
2. Bot saúda pelo nome capturado e apresenta os 3 planos e valores.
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
    teclado_acesso_vip,
    teclado_checkout,
    teclado_escolha_planos,
)
from app.core.config import get_settings
from app.domain.exceptions import (
    CodigoJaResgatadoError,
    EmailJaUtilizadoError,
    PagamentoNaoAprovadoError,
    PlanoNaoEncontradoError,
    UsuarioBanidoError,
)
from app.services.assinatura_service import AssinaturaService
from app.services.catalogo_service import CatalogoService

router = Router(name="fluxo_cliente")


def _montar_texto_boas_vindas(nome_usuario: str, planos: list) -> str:
    """Formata a mensagem personalizada (Passo 2) com escape seguro de HTML."""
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


# ---------------------------------------------------------------------------
# PASSOS 1 e 2: Início da conversa (/start) + Saudação personalizada + Planos
# ---------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------
# PASSOS 3 e 4: Escolha do plano + Link Mercado Pago + Opção de Voltar
# ---------------------------------------------------------------------------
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
        await callback.message.edit_text(f"⚠️ {exc}")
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


# ---------------------------------------------------------------------------
# PASSO 4 (Botão Voltar): Retorna para a lista de planos sem poluir o chat
# ---------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------
# PASSOS 5 e 6: Verificação do pagamento + Tratamento de falha + Acesso VIP
# ---------------------------------------------------------------------------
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
    nome_usuario = html.escape(callback.from_user.first_name or "Assinante")
    simular_falha = callback_data.acao == "simular_erro"

    try:
        resultado = await assinatura_service.confirmar_pagamento_e_liberar_vip(
            conn=conn,
            bot=bot,
            id_telegram=id_telegram,
            codigo_pagamento=callback_data.codigo,
            simular_falha=simular_falha,
        )
    except CodigoJaResgatadoError:
        await callback.message.answer(
            "⚠️ <b>Este código de pagamento já foi resgatado.</b>\n"
            "Cada comprovante PIX/Mercado Pago pode ser utilizado apenas uma vez."
        )
        return
    except EmailJaUtilizadoError:
        await callback.message.answer(
            "🚫 <b>E-mail já vinculado a outra conta.</b>\n"
            "O e-mail deste pagamento já foi usado para ativar outro usuário no Telegram."
        )
        return
    except PagamentoNaoAprovadoError as exc:
        # Passo 5 (Caminho de Erro): Explica claramente o motivo da falha
        await callback.message.answer(
            f"❌ <b>Não foi possível confirmar seu pagamento!</b>\n\n"
            f"<b>Motivo:</b> {html.escape(str(exc))}\n\n"
            f"Se você acabou de pagar via PIX, aguarde alguns segundos e clique novamente "
            f"em <b>Já paguei! Liberar meu acesso</b>, ou gere uma nova cobrança pelo comando /start."
        )
        return

    # Passo 6 (Caminho de Sucesso): Parabeniza e libera acesso ao Grupo VIP
    validade_fmt = resultado.nova_data_vencimento.strftime("%d/%m/%Y às %H:%M UTC")

    if resultado.agendado_como_proximo:
        texto_sucesso = (
            f"🎉 <b>Parabéns, {nome_usuario}! Renovação antecipada confirmada!</b>\n\n"
            f"Como você já possui uma assinatura ativa, seu novo plano "
            f"<b>{html.escape(resultado.plano_nome)}</b> ficou salvo como <b>próximo plano</b> "
            f"e será ativado automaticamente assim que o atual vencer (<b>{validade_fmt}</b>).\n\n"
            f"Seu link exclusivo de acesso ao Grupo VIP continua disponível abaixo:"
        )
    else:
        texto_sucesso = (
            f"🎉 <b>Parabéns, {nome_usuario}! Seu pagamento foi aprovado!</b>\n\n"
            f"✅ <b>Plano ativado:</b> {html.escape(resultado.plano_nome)}\n"
            f"📅 <b>Válido até:</b> {validade_fmt}\n\n"
            f"Toque no botão abaixo para entrar no <b>Grupo VIP</b>. "
            f"<i>Atenção: o link é pessoal e válido para apenas 1 entrada.</i>"
        )

    await callback.message.edit_text(
        texto_sucesso,
        reply_markup=teclado_acesso_vip(resultado.link_convite_vip),
    )