
"""
Camada de Repositório: Controle da tabela `transacoes`.
Garante rastreabilidade financeira, impede duplicidade por código PIX
e bloqueia pagamentos vindos de e-mails vinculados a contas banidas.
"""

from decimal import Decimal
from typing import Optional
from psycopg import AsyncConnection
from app.domain.models import Transacao


class TransacaoRepository:
    async def criar_transacao_pendente(
        self,
        conn: AsyncConnection,
        codigo: str,
        id_telegram: int,
        plano_id: int,
        valor: Decimal,
    ) -> Transacao:
        query = """
            INSERT INTO transacoes (codigo, id_telegram, plano_id, valor, status)
            VALUES (%s, %s, %s, %s, 'pendente')
            RETURNING id, codigo, email, id_telegram, plano_id, valor, status;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (codigo, id_telegram, plano_id, valor))
            row = await cur.fetchone()
            return Transacao(**row)

    async def buscar_por_codigo(
        self, conn: AsyncConnection, codigo: str
    ) -> Optional[Transacao]:
        query = """
            SELECT id, codigo, email, id_telegram, plano_id, valor, status
            FROM transacoes
            WHERE codigo = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (codigo,))
            row = await cur.fetchone()
            return Transacao(**row) if row else None

    async def email_pertence_a_usuario_banido(
        self, conn: AsyncConnection, email: str
    ) -> bool:
        """
        Verifica se o e-mail do pagador já está associado a alguma conta banida,
        permitindo que clientes legítimos paguem assinaturas para terceiros.
        """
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
        self, conn: AsyncConnection, codigo: str, email: Optional[str]
    ) -> None:
        query = """
            UPDATE transacoes
            SET status = 'resgatado',
                email = COALESCE(%s, email),
                atualizado_em = NOW()
            WHERE codigo = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (email, codigo))

    async def marcar_como_recusada(self, conn: AsyncConnection, codigo: str) -> None:
        query = """
            UPDATE transacoes
            SET status = 'recusado',
                atualizado_em = NOW()
            WHERE codigo = %s;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (codigo,))