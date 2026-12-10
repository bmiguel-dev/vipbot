"""
Camada de Repositório: Consulta permissões na tabela `admins`.
"""

from psycopg import AsyncConnection


class AdminRepository:
    async def eh_admin(self, conn: AsyncConnection, id_telegram: int) -> bool:
        query = """
            SELECT 1
            FROM admins
            WHERE id_telegram = %s
            LIMIT 1;
        """
        async with conn.cursor() as cur:
            await cur.execute(query, (id_telegram,))
            return (await cur.fetchone()) is not None