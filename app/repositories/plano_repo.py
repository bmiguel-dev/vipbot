"""
Camada de Repositório: Queries SQL puras da tabela `planos`.
"""

from decimal import Decimal
from typing import Optional
from psycopg import AsyncConnection
from app.domain.models import Plano


class PlanoRepository:
    async def listar_ativos(self, conn: AsyncConnection) -> list[Plano]:
        query = """
            SELECT id, nome, duracao_dias, valor, descricao, ativo
            FROM planos
            WHERE ativo = TRUE
            ORDER BY duracao_dias ASC;
        """
        async with conn.cursor() as cur:
            await cur.execute(query)
            rows = await cur.fetchall()
            return [Plano(**row) for row in rows]

    async def listar_todos(self, conn: AsyncConnection) -> list[Plano]:
        """Lista todos os planos (ativos e inativos) ordenados por ID para o painel admin."""
        query = """
            SELECT id, nome, duracao_dias, valor, descricao, ativo
            FROM planos
            ORDER BY id ASC;
        """
        async with conn.cursor() as cur:
            await cur.execute(query)
            rows = await cur.fetchall()
            return [Plano(**row) for row in rows]

    async def buscar_por_id(self, conn: AsyncConnection, plano_id: int) -> Optional[Plano]:
        query = """
            SELECT id, nome, duracao_dias, valor, descricao, ativo
            FROM planos
            WHERE id = %s AND ativo = TRUE;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (plano_id,))
            row = await cur.fetchone()
            return Plano(**row) if row else None

    async def buscar_por_id_qualquer_status(
        self, conn: AsyncConnection, plano_id: int
    ) -> Optional[Plano]:
        query = """
            SELECT id, nome, duracao_dias, valor, descricao, ativo
            FROM planos
            WHERE id = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (plano_id,))
            row = await cur.fetchone()
            return Plano(**row) if row else None

    async def criar_plano(
        self,
        conn: AsyncConnection,
        nome: str,
        duracao_dias: int,
        valor: Decimal,
        descricao: str,
    ) -> Plano:
        query = """
            INSERT INTO planos (nome, duracao_dias, valor, descricao, ativo)
            VALUES (%s, %s, %s, %s, TRUE)
            RETURNING id, nome, duracao_dias, valor, descricao, ativo;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (nome, duracao_dias, valor, descricao))
            row = await cur.fetchone()
            return Plano(**row)

    async def alternar_status_plano(
        self, conn: AsyncConnection, plano_id: int
    ) -> Optional[Plano]:
        """Inverte o booleano `ativo` do plano (True -> False ou False -> True)."""
        query = """
            UPDATE planos
            SET ativo = NOT ativo
            WHERE id = %s
            RETURNING id, nome, duracao_dias, valor, descricao, ativo;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (plano_id,))
            row = await cur.fetchone()
            return Plano(**row) if row else None