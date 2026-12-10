"""
Camada de Serviço: Gerencia o catálogo de planos aplicando o padrão Cache-Aside
com Redis (TTL de 5 minutos) para evitar consultas repetidas ao PostgreSQL a cada `/start`.
"""

import json
from typing import Optional
import redis.asyncio as redis
from psycopg import AsyncConnection
from app.domain.models import Plano
from app.repositories.plano_repo import PlanoRepository


class CatalogoService:
    CACHE_KEY = "vipbot:planos:ativos"
    CACHE_TTL = 300  # 5 minutos

    def __init__(self, plano_repo: PlanoRepository) -> None:
        self.plano_repo = plano_repo

    async def obter_planos_ativos(
        self, conn: AsyncConnection, redis_client: redis.Redis
    ) -> list[Plano]:
        cached = await redis_client.get(self.CACHE_KEY)
        if cached:
            dados = json.loads(cached)
            return [Plano(**item) for item in dados]

        planos = await self.plano_repo.listar_ativos(conn)
        if planos:
            serializado = json.dumps([p.model_dump(mode="json") for p in planos])
            await redis_client.set(self.CACHE_KEY, serializado, ex=self.CACHE_TTL)

        return planos

    async def obter_plano_por_id(
        self, conn: AsyncConnection, plano_id: int
    ) -> Optional[Plano]:
        return await self.plano_repo.buscar_por_id(conn, plano_id)

    async def invalidar_cache(self, redis_client: redis.Redis) -> None:
        await redis_client.delete(self.CACHE_KEY)