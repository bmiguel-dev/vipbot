"""
Camada de Repositório: Controle da tabela `transacoes`.
Garante rastreabilidade financeira, trava antifraude, reembolsos e exportação.
"""

from decimal import Decimal
from typing import Any, Optional
from psycopg import AsyncConnection
from app.domain.models import Transacao


class TransacaoRepository:
    _SELECT_COLS = """
        id, codigo, email, id_telegram, plano_id, valor, status,
        eh_renovacao, eh_primeira_compra, criado_em, pago_em, reembolsado_em
    """

    async def criar_transacao_pendente(
        self,
        conn: AsyncConnection,
        codigo: str,
        id_telegram: int,
        plano_id: int,
        valor: Decimal,
    ) -> Transacao:
        query = f"""
            INSERT INTO transacoes (codigo, id_telegram, plano_id, valor, status)
            VALUES (%s, %s, %s, %s, 'pendente')
            RETURNING {self._SELECT_COLS};
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (codigo, id_telegram, plano_id, valor))
            row = await cur.fetchone()
            return Transacao(**row)

    async def buscar_por_codigo(
        self, conn: AsyncConnection, codigo: str
    ) -> Optional[Transacao]:
        query = f"""
            SELECT {self._SELECT_COLS}
            FROM transacoes
            WHERE codigo = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (codigo,))
            row = await cur.fetchone()
            return Transacao(**row) if row else None

    async def cliente_ja_comprou_antes(
        self, conn: AsyncConnection, id_telegram: int
    ) -> bool:
        query = """
            SELECT 1
            FROM transacoes
            WHERE id_telegram = %s
              AND status IN ('resgatado', 'reembolsado')
            LIMIT 1;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (id_telegram,))
            return (await cur.fetchone()) is not None

    async def email_pertence_a_usuario_banido(
        self, conn: AsyncConnection, email: str
    ) -> bool:
        query = """
            SELECT 1
            FROM transacoes t
            INNER JOIN clientes c ON c.id_telegram = t.id_telegram
            WHERE LOWER(t.email) = LOWER(%s)
              AND c.status = 'banido'
            LIMIT 1;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (email,))
            return (await cur.fetchone()) is not None

    async def marcar_como_resgatada(
        self,
        conn: AsyncConnection,
        codigo: str,
        email: Optional[str],
        eh_renovacao: bool,
        eh_primeira_compra: bool,
    ) -> None:
        query = """
            UPDATE transacoes
            SET status = 'resgatado',
                email = COALESCE(%s, email),
                eh_renovacao = %s,
                eh_primeira_compra = %s,
                pago_em = NOW(),
                atualizado_em = NOW()
            WHERE codigo = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (email, eh_renovacao, eh_primeira_compra, codigo))

    async def marcar_como_recusada(self, conn: AsyncConnection, codigo: str) -> None:
        query = """
            UPDATE transacoes
            SET status = 'recusado',
                atualizado_em = NOW()
            WHERE codigo = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (codigo,))

    async def marcar_como_reembolsada(
        self, conn: AsyncConnection, codigo: str
    ) -> Optional[Transacao]:
        query = f"""
            UPDATE transacoes
            SET status = 'reembolsado',
                reembolsado_em = NOW(),
                atualizado_em = NOW()
            WHERE codigo = %s
              AND status = 'resgatado'
            RETURNING {self._SELECT_COLS};
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (codigo,))
            row = await cur.fetchone()
            return Transacao(**row) if row else None

    async def listar_para_planilha(
        self, conn: AsyncConnection, ids: list[int] | None = None
    ) -> list[dict[str, Any]]:
        base = """
            SELECT
                t.id,
                t.criado_em,
                t.pago_em,
                t.reembolsado_em,
                t.codigo,
                t.id_telegram,
                c.nome AS cliente_nome,
                t.email,
                p.nome AS plano_nome,
                t.eh_primeira_compra,
                t.eh_renovacao,
                t.valor,
                t.status
            FROM transacoes t
            LEFT JOIN clientes c ON c.id_telegram = t.id_telegram
            LEFT JOIN planos p ON p.id = t.plano_id
        """
        async with conn.cursor() as cur:
            if ids:
                await cur.execute(
                    base + " WHERE t.id = ANY(%s::int[]) ORDER BY t.id ASC;",
                    (ids,),
                )
            else:
                await cur.execute(base + " ORDER BY t.id ASC;")
            return list(await cur.fetchall())