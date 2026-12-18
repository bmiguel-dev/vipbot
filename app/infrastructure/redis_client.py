"""
Camada de Infraestrutura: Cliente Redis assíncrono para:
1. Armazenamento de estados da FSM do aiogram (`RedisStorage`).
2. Deduplicação de webhooks (idempotência por `update_id`).
3. Cache de leitura rápida dos planos ativos.
4. Dirty flags para sincronização em lote com o Google Sheets.
"""

from collections.abc import Iterable
import redis.asyncio as redis

ABA_LOG_DIAS = "log_dias"
ABA_LOG_MES = "log_mes"
ABA_TRANSACOES = "transacoes"
ABA_CLIENTES = "clientes"
ABA_METRICAS_TOTAL = "metricas_total"

TODAS_ABAS_SINCRONIZADAS = (
    ABA_LOG_DIAS,
    ABA_LOG_MES,
    ABA_TRANSACOES,
    ABA_CLIENTES,
    ABA_METRICAS_TOTAL,
)

SHEETS_DIRTY_ABAS_KEY = "sheets:dirty:abas"
SHEETS_DIRTY_TX_IDS_KEY = "sheets:dirty:transacoes:ids"


def create_redis_client(redis_url: str) -> redis.Redis:
    """Instancia cliente Redis decodificando strings automaticamente."""
    return redis.from_url(redis_url, decode_responses=True)


async def registrar_update_idempotente(
    redis_client: redis.Redis,
    update_id: int,
    ttl_seconds: int = 86400,
) -> bool:
    """
    Tenta gravar a chave `tg:update:{update_id}` usando `SET ... NX`.
    - Retorna `True` se for a primeira vez que o evento chega (pode processar).
    - Retorna `False` se for um reenvio duplicado do Telegram (ignorar).
    """
    chave = f"tg:update:{update_id}"
    inserido = await redis_client.set(chave, "1", ex=ttl_seconds, nx=True)
    return bool(inserido)


async def marcar_abas_sujas(
    redis_client: redis.Redis,
    abas: Iterable[str],
    transacao_ids: Iterable[int] | None = None,
) -> None:
    """Marca quais abas precisam ser sincronizadas no próximo ciclo do worker."""
    abas_lista = list(set(abas))
    if not abas_lista and not transacao_ids:
        return

    async with redis_client.pipeline(transaction=True) as pipe:
        if abas_lista:
            pipe.sadd(SHEETS_DIRTY_ABAS_KEY, *abas_lista)
        if transacao_ids:
            ids_str = [str(tx_id) for tx_id in set(transacao_ids)]
            if ids_str:
                pipe.sadd(SHEETS_DIRTY_TX_IDS_KEY, *ids_str)
        await pipe.execute()


async def coletar_abas_sujas(redis_client: redis.Redis) -> tuple[set[str], list[int]]:
    """Lê e limpa atomicamente as dirty flags (evita perder eventos concorrentes)."""
    async with redis_client.pipeline(transaction=True) as pipe:
        pipe.smembers(SHEETS_DIRTY_ABAS_KEY)
        pipe.delete(SHEETS_DIRTY_ABAS_KEY)
        pipe.smembers(SHEETS_DIRTY_TX_IDS_KEY)
        pipe.delete(SHEETS_DIRTY_TX_IDS_KEY)
        resultados = await pipe.execute()

    abas = set(resultados[0] or [])
    tx_ids = sorted(int(x) for x in (resultados[2] or []) if str(x).isdigit())
    return abas, tx_ids