"""
Camada de Infraestrutura: Gerencia o pool de conexões assíncronas do PostgreSQL
usando psycopg3 (`AsyncConnectionPool`).
"""

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def create_db_pool(database_url: str) -> AsyncConnectionPool:
    """
    Cria o pool assíncrono configurado com `dict_row` para que todas as queries
    retornem dicionários (`row["coluna"]`) prontos para alimentar os modelos Pydantic.
    `open=False` permite abrir o pool de forma controlada dentro do `lifespan`.
    """
    return AsyncConnectionPool(
        conninfo=database_url,
        min_size=2,
        max_size=10,
        open=False,
        kwargs={"row_factory": dict_row},
    )