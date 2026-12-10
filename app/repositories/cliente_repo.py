"""
Camada de Repositório: Persistência e atualização de estado dos clientes VIP.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional
from psycopg import AsyncConnection
from app.domain.models import AssinanteDetalhado, Cliente


class ClienteRepository:
    async def buscar_por_telegram_id(
        self, conn: AsyncConnection, id_telegram: int
    ) -> Optional[Cliente]:
        query = """
            SELECT id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status
            FROM clientes
            WHERE id_telegram = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (id_telegram,))
            row = await cur.fetchone()
            return Cliente(**row) if row else None

    async def buscar_detalhes_por_telegram_id(
        self, conn: AsyncConnection, id_telegram: int
    ) -> Optional[AssinanteDetalhado]:
        """Busca dados do cliente fazendo JOIN com `planos` para obter o nome do plano."""
        query = """
            SELECT
                c.id,
                c.id_telegram,
                c.nome,
                c.plano_id,
                p.nome AS plano_nome,
                c.data_vencimento,
                c.proximo_plano_id,
                pp.nome AS proximo_plano_nome,
                c.status
            FROM clientes c
            LEFT JOIN planos p ON c.plano_id = p.id
            LEFT JOIN planos pp ON c.proximo_plano_id = pp.id
            WHERE c.id_telegram = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (id_telegram,))
            row = await cur.fetchone()
            return AssinanteDetalhado(**row) if row else None

    async def criar_ou_atualizar_lead(
        self, conn: AsyncConnection, id_telegram: int, nome: str
    ) -> Cliente:
        query = """
            INSERT INTO clientes (id_telegram, nome, status)
            VALUES (%s, %s, 'vencido')
            ON CONFLICT (id_telegram)
            DO UPDATE SET nome = EXCLUDED.nome
            RETURNING id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (id_telegram, nome))
            row = await cur.fetchone()
            return Cliente(**row)

    async def ativar_assinatura(
        self,
        conn: AsyncConnection,
        id_telegram: int,
        plano_id: int,
        duracao_dias: int,
    ) -> Cliente:
        nova_validade = datetime.now(timezone.utc) + timedelta(days=duracao_dias)
        query = """
            UPDATE clientes
            SET plano_id = %s,
                data_vencimento = %s,
                status = 'ativo'
            WHERE id_telegram = %s
            RETURNING id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (plano_id, nova_validade, id_telegram))
            row = await cur.fetchone()
            return Cliente(**row)

    async def agendar_proximo_plano(
        self,
        conn: AsyncConnection,
        id_telegram: int,
        proximo_plano_id: int,
    ) -> Cliente:
        query = """
            UPDATE clientes
            SET proximo_plano_id = %s
            WHERE id_telegram = %s
            RETURNING id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (proximo_plano_id, id_telegram))
            row = await cur.fetchone()
            return Cliente(**row)

    async def contar_por_status(self, conn: AsyncConnection, status: str) -> int:
        query = """
            SELECT COUNT(*) AS total
            FROM clientes
            WHERE status = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (status,))
            row = await cur.fetchone()
            return int(row["total"]) if row else 0

    async def banir_cliente(
        self, conn: AsyncConnection, id_telegram: int
    ) -> Optional[Cliente]:
        query = """
            UPDATE clientes
            SET status = 'banido',
                proximo_plano_id = NULL
            WHERE id_telegram = %s
            RETURNING id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (id_telegram,))
            row = await cur.fetchone()
            return Cliente(**row) if row else None

    async def listar_ids_por_status(
        self, conn: AsyncConnection, status: str
    ) -> list[int]:
        query = """
            SELECT id_telegram
            FROM clientes
            WHERE status = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (status,))
            rows = await cur.fetchall()
            return [int(r["id_telegram"]) for r in rows]