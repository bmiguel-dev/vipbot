"""
Camada de Infraestrutura: Cliente Redis assíncrono para:
1. Armazenamento de estados da FSM do aiogram (`RedisStorage`).
2. Deduplicação de webhooks (idempotência por `update_id`).
3. Cache de leitura rápida dos planos ativos.
"""

import redis.asyncio as redis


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