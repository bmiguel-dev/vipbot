"""
Handlers do Fluxo Administrativo (9 comandos):
1. /ativo
2. /expirados
3. /assinante <id_telegram>
4. /banir <id_telegram>
5. /vendas_hoje
6. /vendas_ontem
7. /criar_plano (com FSM + botão Cancelar)
8. /status_plano (com FSM + botão Cancelar)
9. /msg_vencidos <texto>
"""

from decimal import Decimal, InvalidOperation
import html
from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
import redis.asyncio as redis
from app.bot.filter import IsAdminFilter
from app.bot.keyboards.admin_kb import AdminCallback, teclado_cancelar_admin
from app.domain.models import Plano
from app.services.admin_service import AdminService

router = Router(name="fluxo_admin")
router.message.filter(IsAdminFilter())
router.callback_query.filter(IsAdminFilter())


class AdminPlanoStates(StatesGroup):
    aguardando_dados_criacao = State()
    aguardando_id_status = State()


def _formatar_lista_planos_admin(planos: list[Plano]) -> str:
    if not planos:
        return "<i>Nenhum plano cadastrado no banco de dados.</i>"

    linhas = []
    for p in planos:
        status_txt = "✅ Ativo" if p.ativo else "🔴 Inativo (Fora de ar)"
        valor_fmt = f"R$ {p.valor:.2f}".replace(".", ",")
        linhas.append(
            f"• <b>ID {p.id}</b> — {html.escape(p.nome)} ({p.duracao_dias} dias) | "
            f"<b>{valor_fmt}</b> | {status_txt}"
        )
    return "\n".join(linhas)


# ---------------------------------------------------------------------------
# Callback global de Cancelamento para fluxos FSM do Admin
# ---------------------------------------------------------------------------
@router.callback_query(AdminCallback.filter(F.acao == "cancelar"))
async def cancelar_operacao_admin(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer("Operação cancelada.")
    if callback.message:
        await callback.message.edit_text("❌ Operação cancelada pelo administrador.")


# ---------------------------------------------------------------------------
# 1. /ativo -> Contabiliza clientes com status = 'ativo'
# ---------------------------------------------------------------------------
@router.message(Command("ativo"))
async def cmd_ativo(
    message: Message,
    state: FSMContext,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    await state.clear()
    total = await admin_service.contar_ativos(conn)
    await message.answer(f"✅ <b>Assinaturas ativas no momento:</b> <code>{total}</code>")


# ---------------------------------------------------------------------------
# 2. /expirados -> Contabiliza clientes com status = 'vencido'
# ---------------------------------------------------------------------------
@router.message(Command("expirados"))
async def cmd_expirados(
    message: Message,
    state: FSMContext,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    await state.clear()
    total = await admin_service.contar_expirados(conn)
    await message.answer(f"⏳ <b>Clientes com status vencido:</b> <code>{total}</code>")


# ---------------------------------------------------------------------------
# 3. /assinante <id_telegram> -> Dados do cliente + JOIN com tabela `planos`
# ---------------------------------------------------------------------------
@router.message(Command("assinante"))
async def cmd_assinante(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    await state.clear()
    if not command.args or not command.args.strip().isdigit():
        await message.answer(
            "⚠️ Informe o ID do Telegram do assinante.\n"
            "<b>Exemplo:</b> <code>/assinante 123456789</code>"
        )
        return

    id_telegram = int(command.args.strip())
    assinante = await admin_service.buscar_assinante(conn, id_telegram)

    if not assinante:
        await message.answer(
            f"❌ Nenhum registro encontrado para o ID <code>{id_telegram}</code>."
        )
        return

    plano_info = (
        f"{html.escape(assinante.plano_nome)} (ID: <code>{assinante.plano_id}</code>)"
        if assinante.plano_id and assinante.plano_nome
        else "Nenhum plano vinculado"
    )
    proximo_info = (
        f"{html.escape(assinante.proximo_plano_nome)} (ID: <code>{assinante.proximo_plano_id}</code>)"
        if assinante.proximo_plano_id and assinante.proximo_plano_nome
        else "Nenhum"
    )
    vencimento_txt = (
        assinante.data_vencimento.strftime("%d/%m/%Y às %H:%M UTC")
        if assinante.data_vencimento
        else "—"
    )

    texto = (
        f"👤 <b>Ficha do Assinante</b>\n\n"
        f"• <b>ID Interno:</b> <code>{assinante.id}</code>\n"
        f"• <b>ID Telegram:</b> <code>{assinante.id_telegram}</code>\n"
        f"• <b>Nome:</b> {html.escape(assinante.nome)}\n"
        f"• <b>Status:</b> <code>{assinante.status}</code>\n"
        f"• <b>Plano Atual:</b> {plano_info}\n"
        f"• <b>Vencimento:</b> {vencimento_txt}\n"
        f"• <b>Próximo Plano Agendado:</b> {proximo_info}"
    )
    await message.answer(texto)


# ---------------------------------------------------------------------------
# 4. /banir <id_telegram> -> Muda status para 'banido' e remove do grupo
# ---------------------------------------------------------------------------
@router.message(Command("banir"))
async def cmd_banir(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    bot: Bot,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    await state.clear()
    if not command.args or not command.args.strip().isdigit():
        await message.answer(
            "⚠️ Informe o ID do Telegram do usuário a ser banido.\n"
            "<b>Exemplo:</b> <code>/banir 123456789</code>"
        )
        return

    id_telegram = int(command.args.strip())
    encontrado, detalhe = await admin_service.banir_cliente(conn, bot, id_telegram)

    if not encontrado:
        await message.answer(f"❌ {html.escape(detalhe)}")
        return

    await message.answer(
        f"🚫 <b>Cliente banido com sucesso!</b>\n"
        f"• <b>ID Telegram:</b> <code>{id_telegram}</code>\n"
        f"• <b>Grupo VIP:</b> {html.escape(detalhe)}"
    )


# ---------------------------------------------------------------------------
# 5. /vendas_hoje -> Retorna indicador `vendas_hoje` da tabela `vendas`
# ---------------------------------------------------------------------------
@router.message(Command("vendas_hoje"))
async def cmd_vendas_hoje(
    message: Message,
    state: FSMContext,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    await state.clear()
    relatorio = await admin_service.obter_vendas_hoje(conn)
    await message.answer(
        f"💰 <b>Vendas Hoje:</b> <code>{relatorio.vendas_hoje}</code>\n\n"
        f"• <b>Mensal:</b> {relatorio.qtd_plano_mensal}\n"
        f"• <b>Semestral:</b> {relatorio.qtd_plano_semestral}\n"
        f"• <b>Anual:</b> {relatorio.qtd_plano_anual}\n"
        f"• <b>Renovações antecipadas:</b> {relatorio.qtd_renovacoes}"
    )


# ---------------------------------------------------------------------------
# 6. /vendas_ontem -> Retorna indicador `vendas_ontem` da tabela `vendas`
# ---------------------------------------------------------------------------
@router.message(Command("vendas_ontem"))
async def cmd_vendas_ontem(
    message: Message,
    state: FSMContext,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    await state.clear()
    total_ontem = await admin_service.obter_vendas_ontem(conn)
    await message.answer(f"📅 <b>Vendas Ontem:</b> <code>{total_ontem}</code>")


# ---------------------------------------------------------------------------
# 7. /criar_plano -> Lista planos atuais, pede dados separados por vírgula + Cancelar
# ---------------------------------------------------------------------------
@router.message(Command("criar_plano"))
async def cmd_criar_plano(
    message: Message,
    state: FSMContext,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    planos = await admin_service.listar_todos_planos(conn)
    lista_txt = _formatar_lista_planos_admin(planos)

    await state.set_state(AdminPlanoStates.aguardando_dados_criacao)
    await message.answer(
        f"📦 <b>Planos Atuais Cadastrados:</b>\n\n"
        f"{lista_txt}\n\n"
        f"➕ <b>Cadastrar Novo Plano</b>\n"
        f"Envie uma mensagem seguindo exatamente o formato separado por vírgula:\n"
        f"<code>nome, duracao_dias, valor, descricao</code>\n\n"
        f"<b>Exemplo:</b>\n"
        f"<code>Trimestral, 90, 129.90, Acesso VIP por 3 meses + suporte prioritário.</code>",
        reply_markup=teclado_cancelar_admin(),
    )


@router.message(AdminPlanoStates.aguardando_dados_criacao, F.text)
async def processar_criacao_plano(
    message: Message,
    state: FSMContext,
    conn: AsyncConnection,
    redis: redis.Redis,
    admin_service: AdminService,
) -> None:
    if not message.text:
        return

    # maxsplit=3 permite que a descrição contenha vírgulas sem quebrar o parser
    partes = [p.strip() for p in message.text.split(",", maxsplit=3)]
    if len(partes) != 4 or not all(partes):
        await message.answer(
            "⚠️ <b>Formato inválido!</b> Envie os 4 campos separados por vírgula:\n"
            "<code>nome, duracao_dias, valor, descricao</code>",
            reply_markup=teclado_cancelar_admin(),
        )
        return

    nome, duracao_str, valor_str, descricao = partes

    try:
        duracao_dias = int(duracao_str)
        if duracao_dias <= 0:
            raise ValueError
    except ValueError:
        await message.answer(
            "⚠️ <b>Duração inválida.</b> Informe um número inteiro positivo de dias (ex: <code>90</code>).",
            reply_markup=teclado_cancelar_admin(),
        )
        return

    try:
        valor = Decimal(valor_str.replace("R$", "").strip())
        if valor <= 0:
            raise InvalidOperation
    except InvalidOperation:
        await message.answer(
            "⚠️ <b>Valor inválido.</b> Use ponto para centavos (ex: <code>129.90</code>).",
            reply_markup=teclado_cancelar_admin(),
        )
        return

    try:
        novo_plano = await admin_service.criar_plano(
            conn=conn,
            redis_client=redis,
            nome=nome,
            duracao_dias=duracao_dias,
            valor=valor,
            descricao=descricao,
        )
    except UniqueViolation:
        await message.answer(
            f"⚠️ Já existe um plano com o nome <b>{html.escape(nome)}</b>. Escolha outro nome:",
            reply_markup=teclado_cancelar_admin(),
        )
        return

    await state.clear()
    valor_fmt = f"R$ {novo_plano.valor:.2f}".replace(".", ",")
    await message.answer(
        f"✅ <b>Plano criado com sucesso!</b>\n\n"
        f"• <b>ID:</b> <code>{novo_plano.id}</code>\n"
        f"• <b>Nome:</b> {html.escape(novo_plano.nome)}\n"
        f"• <b>Duração:</b> {novo_plano.duracao_dias} dias\n"
        f"• <b>Valor:</b> {valor_fmt}\n"
        f"• <b>Ativo:</b> <code>True</code>"
    )


# ---------------------------------------------------------------------------
# 8. /status_plano -> Lista planos + IDs + Cancelar e altera `ativo` para False
# ---------------------------------------------------------------------------
@router.message(Command("status_plano"))
async def cmd_status_plano(
    message: Message,
    state: FSMContext,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    planos = await admin_service.listar_todos_planos(conn)
    if not planos:
        await message.answer("⚠️ Não há planos cadastrados no banco de dados.")
        return

    lista_txt = _formatar_lista_planos_admin(planos)
    await state.set_state(AdminPlanoStates.aguardando_id_status)
    await message.answer(
        f"⚙️ <b>Gerenciar Status dos Planos</b>\n\n"
        f"{lista_txt}\n\n"
        f"Digite o <b>ID do plano</b> que deseja desativar (ou reativar):",
        reply_markup=teclado_cancelar_admin(),
    )


@router.message(AdminPlanoStates.aguardando_id_status, F.text)
async def processar_status_plano(
    message: Message,
    state: FSMContext,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    if not message.text or not message.text.strip().isdigit():
        await message.answer(
            "⚠️ Envie apenas o número do <b>ID do plano</b> (ex: <code>2</code>).",
            reply_markup=teclado_cancelar_admin(),
        )
        return

    plano_id = int(message.text.strip())
    plano_atualizado = await admin_service.alterar_status_plano(conn, plano_id)

    if not plano_atualizado:
        await message.answer(
            f"❌ Plano com ID <code>{plano_id}</code> não encontrado. Tente outro ID:",
            reply_markup=teclado_cancelar_admin(),
        )
        return

    await state.clear()
    estado_txt = "ATIVO (True)" if plano_atualizado.ativo else "DESATIVADO (False)"
    obs_cache = (
        "\n<i>Ele sairá da vitrine na próxima atualização do cache (até 5 min). "
        "Se alguém clicar nele antes disso, verá que está fora de ar.</i>"
        if not plano_atualizado.ativo
        else ""
    )

    await message.answer(
        f"✅ <b>Status atualizado!</b>\n"
        f"• <b>Plano:</b> {html.escape(plano_atualizado.nome)} (ID: <code>{plano_atualizado.id}</code>)\n"
        f"• <b>Novo status:</b> <code>{estado_txt}</code>"
        f"{obs_cache}"
    )


# ---------------------------------------------------------------------------
# 9. /msg_vencidos <texto> -> Dispara mensagem para todos os clientes 'vencido'
# ---------------------------------------------------------------------------
@router.message(Command("msg_vencidos"))
async def cmd_msg_vencidos(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    bot: Bot,
    conn: AsyncConnection,
    admin_service: AdminService,
) -> None:
    await state.clear()
    if not command.args or not command.args.strip():
        await message.answer(
            "⚠️ Informe o texto da mensagem logo após o comando.\n"
            "<b>Exemplo:</b> <code>/msg_vencidos Olá! Seu plano VIP venceu. Envie /start para renovar.</code>"
        )
        return

    texto_disparo = command.args.strip()
    status_msg = await message.answer("⏳ Enviando mensagem para os clientes vencidos...")

    resultado = await admin_service.enviar_mensagem_vencidos(conn, bot, texto_disparo)

    await status_msg.edit_text(
        f"📣 <b>Disparo concluído!</b>\n\n"
        f"• <b>Total com status 'vencido':</b> {resultado.total_destinatarios}\n"
        f"• <b>Enviadas com sucesso:</b> {resultado.enviados}\n"
        f"• <b>Falhas (bot bloqueado/inativo):</b> {resultado.falhas}"
    )