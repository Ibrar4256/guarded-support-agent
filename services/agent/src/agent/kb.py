"""The help-centre articles ``search_kb`` reads (ADR-035).

Each article is a Markdown file in ``services/agent/kb``: the file name without ``.md`` is its
id, the first line is ``# `` and the title, then a blank line, then the body. The demo seed
loads them into ``kb_articles`` (ADR-019); the eval seed loads the same files into every case
database. Customer-facing policy only, never an internal control (ADR-009 non-disclosure).

The length limits are also CHECK constraints, and ``search_kb`` cuts what it returns after
fencing and escaping (ADR-028 S2), so an article over a limit is refused here rather than
silently cut in front of a customer.
"""

import re
from dataclasses import dataclass
from pathlib import Path

ARTICLE_ID_PATTERN = r"[a-z0-9][a-z0-9-]{0,63}"
ARTICLE_ID = re.compile(ARTICLE_ID_PATTERN)
TITLE_MAX_CHARS = 100
BODY_MAX_CHARS = 1000
# ``services/agent/kb`` in a source checkout (an editable install); the image copies it to
# ``/app/kb`` and the seed is told so, since an installed package lives elsewhere.
KB_DIR = Path(__file__).resolve().parents[2] / "kb"
TITLE_PREFIX = "# "


class KbError(ValueError):
    """An article file or article is invalid; nothing was loaded."""


@dataclass(frozen=True)
class Article:
    article_id: str
    title: str
    body: str


def check_article(article: Article) -> Article:
    where = article.article_id
    if ARTICLE_ID.fullmatch(article.article_id) is None:
        raise KbError(f"{where!r} is not an article id ({ARTICLE_ID_PATTERN})")
    title = article.title
    if not title.strip() or "\n" in title or title != title.strip():
        raise KbError(f"{where}: the title must be one non-empty line with no outer spaces")
    if len(title) > TITLE_MAX_CHARS:
        raise KbError(f"{where}: the title is {len(title)} characters, over {TITLE_MAX_CHARS}")
    if not article.body.strip():
        raise KbError(f"{where}: the body is empty")
    if len(article.body) > BODY_MAX_CHARS:
        raise KbError(f"{where}: the body is {len(article.body)} characters, over {BODY_MAX_CHARS}")
    return article


def parse_article(article_id: str, text: str) -> Article:
    first, separator, rest = text.partition("\n")
    if not first.startswith(TITLE_PREFIX):
        raise KbError(f"{article_id}: the first line must be '# ' and the title")
    blank, separator, body = rest.partition("\n")
    if not separator or blank.strip():
        raise KbError(f"{article_id}: a blank line must follow the title")
    return check_article(Article(article_id, first.removeprefix(TITLE_PREFIX), body.strip()))


def load_articles(directory: Path = KB_DIR) -> list[Article]:
    """Every ``*.md`` article in ``directory``, by id. An empty or missing KB is refused: a
    deploy that lost its articles must not silently serve none."""
    try:
        paths = sorted(directory.glob("*.md"))
        articles = [parse_article(p.stem, p.read_text(encoding="utf-8")) for p in paths]
    except OSError as exc:
        raise KbError(f"can't read the knowledge base in {directory}: {exc}") from exc
    if not articles:
        raise KbError(f"no articles in {directory}")
    return articles
