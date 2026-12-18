"""
Camada de Repositório: Persistência e atualização de estado dos clientes VIP.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from psycopg import AsyncConnection
from app.domain.models import AssinanteDetalhado, Cliente


class ClienteRepository:
    async def buscar_por_telegram_id(
        self, conn: AsyncConnection, id_telegram: int
    ) -> Optional[Cliente]:
        query = """
            SELECT id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status, criado_em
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
                c.status,
                c.criado_em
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
    ) -> tuple[Cliente, bool]:
        """
        Insere novo usuário com status 'frio' (lead inicial) sem alterar o status
        de clientes já existentes. Retorna `(cliente, eh_novo_ou_mudou_nome)`.
        """
        query = """
            INSERT INTO clientes (id_telegram, nome, status)
            VALUES (%s, %s, 'frio')
            ON CONFLICT (id_telegram)
            DO UPDATE SET nome = EXCLUDED.nome
            RETURNING
                id, id_telegram, nome, plano_id, data_vencimento,
                proximo_plano_id, status, criado_em,
                (xmax = 0) AS inserido;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (id_telegram, nome))
            row = await cur.fetchone()
            inserido = bool(row.pop("inserido"))
            return Cliente(**row), inserido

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
            RETURNING id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status, criado_em;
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
            RETURNING id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status, criado_em;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (proximo_plano_id, id_telegram))
            row = await cur.fetchone()
            return Cliente(**row)

    async def limpar_proximo_plano(
        self, conn: AsyncConnection, id_telegram: int
    ) -> None:
        async with conn.cursor() as cur:
            await cur.execute(
                "UPDATE clientes SET proximo_plano_id = NULL WHERE id_telegram = %s;",
                (id_telegram,),
            )

    async def marcar_como_vencido(
        self, conn: AsyncConnection, id_telegram: int
    ) -> Optional[Cliente]:
        query = """
            UPDATE clientes
            SET status = 'vencido'
            WHERE id_telegram = %s
              AND status != 'banido'
            RETURNING id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status, criado_em;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (id_telegram,))
            row = await cur.fetchone()
            return Cliente(**row) if row else None

    async def processar_vencimentos(self, conn: AsyncConnection) -> tuple[int, int]:
        """
        1) Ativa `proximo_plano_id` quando a assinatura atual vence.
        2) Muda para 'vencido' quem expirou sem plano agendado.
        Retorna `(qtd_promovidos, qtd_expirados)`.
        """
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE clientes c
                SET plano_id = c.proximo_plano_id,
                    data_vencimento = NOW() + make_interval(days => p.duracao_dias),
                    proximo_plano_id = NULL
                FROM planos p
                WHERE p.id = c.proximo_plano_id
                  AND c.status = 'ativo'
                  AND c.data_vencimento IS NOT NULL
                  AND c.data_vencimento <= NOW();
                """
            )
            promovidos = cur.rowcount or 0

            await cur.execute(
                """
                UPDATE clientes
                SET status = 'vencido'
                WHERE status = 'ativo'
                  AND data_vencimento IS NOT NULL
                  AND data_vencimento <= NOW()
                  AND proximo_plano_id IS NULL;
                """
            )
            expirados = cur.rowcount or 0

        return promovidos, expirados

    async def contar_por_status(self, conn: AsyncConnection, status: str) -> int:
        query = "SELECT COUNT(*) AS total FROM clientes WHERE status = %s;"
        async with conn.cursor() as cur:
            await cur.execute(query, (status,))
            row = await cur.fetchone()
            return int(row["total"]) if row else 0

    async def contar_todos_status(self, conn: AsyncConnection) -> dict[str, int]:
        query = "SELECT status, COUNT(*) AS total FROM clientes GROUP BY status;"
        async with conn.cursor() as cur:
            await cur.execute(query)
            return {r["status"]: int(r["total"]) for r in await cur.fetchall()}

    async def obter_snapshot_ativos(
        self, conn: AsyncConnection
    ) -> tuple[dict[int, int], list[int]]:
        """Retorna `(contagem_por_plano_id, lista_ids_telegram_ativos)`."""
        query = """
            SELECT id_telegram, plano_id
            FROM clientes
            WHERE status = 'ativo';
        """
        por_plano: dict[int, int] = {}
        ids_ativos: list[int] = []
        async with conn.cursor() as cur:
            await cur.execute(query)
            for row in await cur.fetchall():
                ids_ativos.append(int(row["id_telegram"]))
                if row["plano_id"] is not None:
                    pid = int(row["plano_id"])
                    por_plano[pid] = por_plano.get(pid, 0) + 1
        return por_plano, ids_ativos

    async def banir_cliente(
        self, conn: AsyncConnection, id_telegram: int
    ) -> Optional[Cliente]:
        query = """
            UPDATE clientes
            SET status = 'banido',
                proximo_plano_id = NULL
            WHERE id_telegram = %s
            RETURNING id, id_telegram, nome, plano_id, data_vencimento, proximo_plano_id, status, criado_em;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (id_telegram,))
            row = await cur.fetchone()
            return Cliente(**row) if row else None

    async def listar_ids_por_status(
        self, conn: AsyncConnection, status: str
    ) -> list[int]:
        query = "SELECT id_telegram FROM clientes WHERE status = %s;"
        async with conn.cursor() as cur:
            await cur.execute(query, (status,))
            return [int(r["id_telegram"]) for r in await cur.fetchall()]

    async def listar_todos_para_planilha(self, conn: AsyncConnection) -> list[dict[str, Any]]:
        query = """
            SELECT
                c.id_telegram,
                c.nome,
                c.status,
                p.nome AS plano_nome,
                c.data_vencimento,
                pp.nome AS proximo_plano_nome,
                c.criado_em
            FROM clientes c
            LEFT JOIN planos p ON c.plano_id = p.id
            LEFT JOIN planos pp ON c.proximo_plano_id = pp.id
            ORDER BY c.id ASC;
        """
        async with conn.cursor() as cur:
            await cur.execute(query)
            return await cur.fetchall()