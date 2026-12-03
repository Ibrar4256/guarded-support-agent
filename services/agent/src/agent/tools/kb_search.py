"""The knowledge-base search tool (ADR-035), a read tool beside ``lookup_order``.

The query is plain text with no identity in it (ADR-020): every customer sees the same help
centre. It goes only to our own database, as a bound parameter. The result is canonical JSON,
``{"results": [{"article_id", "title", "body"}]}`` with at most ``TOP_N`` articles, best first,
or ``{"results": []}``.

Titles and bodies are free text that many people may edit, so each is fenced with the turn's
nonce (ADR-022 Part 3: any free-text field). Each is then capped (ADR-028 S2: cut after
escaping): its JSON-encoded form, fence included, fits a fixed size, so the largest result is a
constant the context-fit bound can count. The seed refuses articles over ``agent.kb``'s limits,
so a real article is never cut; the cut is the bound's guarantee, not an editing tool.
"""

import json
import logging
from collections.abc import Sequence

from pydantic import Field
from sqlalchemy.exc import DBAPIError

from agent.db.kb_search import search_articles
from agent.kb import Article
from agent.tools.contract import ToolArgs, ToolContext, canonical
from agent.turn.prompt import fence

logger = logging.getLogger(__name__)

QUERY_MAX_CHARS = 200
TOP_N = 3
# Each field's JSON-encoded length in the result, fence and quotes included.
ARTICLE_ID_MAX_CHARS = 64
TITLE_RESULT_MAX_CHARS = 200
BODY_RESULT_MAX_CHARS = 1300
CUT_MARK = "..."

NO_RESULTS = canonical({"results": []})
UNAVAILABLE = canonical(
    {"error": "unavailable", "message": "knowledge base search is temporarily unavailable"}
)


class SearchKbArgs(ToolArgs):
    query: str = Field(
        min_length=1,
        max_length=QUERY_MAX_CHARS,
        pattern=r"^[^\x00]*$",
        description=(
            "A few keywords about the policy question, for example 'refund window' or "
            "'ship to Canada'. Never an order ID or personal details."
        ),
    )


async def search_kb(ctx: ToolContext, args: SearchKbArgs) -> str:
    try:
        async with ctx.conn.begin():
            found = await search_articles(ctx.conn, args.query, limit=TOP_N)
    except DBAPIError:
        logger.warning("knowledge base search failed for run %s", ctx.run_id, exc_info=True)
        return UNAVAILABLE
    return results_text(found, ctx.nonce)


def results_text(articles: Sequence[Article], nonce: str) -> str:
    return canonical(
        {
            "results": [
                {
                    "article_id": article.article_id,
                    "title": fenced_within(article.title, nonce, TITLE_RESULT_MAX_CHARS),
                    "body": fenced_within(article.body, nonce, BODY_RESULT_MAX_CHARS),
                }
                for article in articles
            ]
        }
    )


def encoded_chars(text: str) -> int:
    """The length of ``text`` as ``canonical`` writes it: a JSON string, quotes included."""
    return len(json.dumps(text))


def fenced_within(text: str, nonce: str, max_chars: int) -> str:
    """``text`` fenced; if that doesn't fit ``max_chars`` encoded, the longest prefix that does,
    with a cut mark, fenced. Escaping only ever adds characters, so a longer prefix never
    encodes shorter and the search below is sound."""
    whole = fence(text, nonce)
    if encoded_chars(whole) <= max_chars:
        return whole
    low, high = 0, len(text)  # the prefix of length ``low`` fits; ``high`` bounds the answer
    while low < high:
        middle = (low + high + 1) // 2
        if encoded_chars(fence(text[:middle] + CUT_MARK, nonce)) <= max_chars:
            low = middle
        else:
            high = middle - 1
    cut = fence(text[:low] + CUT_MARK, nonce)
    if encoded_chars(cut) > max_chars:
        raise ValueError(f"{max_chars} characters can't hold an empty fence")
    return cut


def largest_result() -> int:
    """The longest text ``search_kb`` can return: ``TOP_N`` articles, each field at its cap."""
    article = {
        "article_id": "a" * ARTICLE_ID_MAX_CHARS,
        "title": "t" * (TITLE_RESULT_MAX_CHARS - 2),
        "body": "b" * (BODY_RESULT_MAX_CHARS - 2),
    }
    return max(len(UNAVAILABLE), len(canonical({"results": [article] * TOP_N})))
