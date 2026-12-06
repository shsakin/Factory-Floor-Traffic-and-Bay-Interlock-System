from pathlib import Path

from psycopg.rows import tuple_row
from psycopg_pool import AsyncConnectionPool


def create_pool(database_url: str, max_size: int = 5) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=max_size,
        kwargs={"row_factory": tuple_row},
        open=False,
    )


async def apply_schema(pool: AsyncConnectionPool) -> None:
    schema_path = Path(__file__).with_name("schema.sql")
    schema = schema_path.read_text(encoding="utf-8")
    async with pool.connection() as connection:
        await connection.execute(schema, prepare=False)
