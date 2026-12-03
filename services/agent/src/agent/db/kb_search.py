"""The knowledge-base query (ADR-035): Postgres full-text search over ``kb_articles``.

The query text is a bound parameter, never SQL. ``websearch_to_tsquery`` accepts any text
without a syntax error; text with no searchable words (only stop words) matches nothing. Ties in
rank are broken by id, so the same query over the same articles always returns the same list,
which is what lets a recording replay exactly.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from agent.kb import Article

SEARCH = text(
    "SELECT id, title, body "
    "FROM kb_articles, websearch_to_tsquery('english'::regconfig, :query) AS query "
    "WHERE search @@ query "
    "ORDER BY ts_rank(search, query) DESC, id "
    "LIMIT :limit"
)


async def search_articles(conn: AsyncConnection, query: str, *, limit: int) -> list[Article]:
    rows = await conn.execute(SEARCH, {"query": query, "limit": limit})
    return [Article(row.id, row.title, row.body) for row in rows]
