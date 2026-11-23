"""
library.py - saves what the search tools found into the library table (Al's library).
Code decides the category and the date, never the model.
"""
import re
from datetime import datetime, timedelta
from urllib.parse import urlparse

import database
from detail import is_failed
from sources import _field

# Which kind of information each search tool finds.
# Only these tools are saved. search_chat and guest_messages are private chats, not library material.
CATEGORY = {
    "news_search": "news",
    "search": "current",
    "trusted_search": "current",   # includes AP, Reuters, BBC, NYT, so it ages like news
    "code_search": "technical",
    "wikipedia": "reference",
    "education_search": "reference",
    "academic_search": "reference",
    "government_search": "reference",
}

# How many days until each category is too old to reuse
REFRESH_DAYS = {"news": 1, "current": 1, "technical": 30, "reference": 90}


# Every answer that comes from the library starts with this, so code can spot it later
MARK = "[From Al's library"


def _query_of(action):
    """The text the agent searched for. LangChain may give a string or a dict like {"__arg1": "mars"}."""
    tool_input = action.tool_input
    if isinstance(tool_input, dict):
        return str(next(iter(tool_input.values()), ""))
    return str(tool_input)


def parse(tool, text):
    """Splits one tool's output into results: a list of (source, title, link, snippet, published)."""
    if tool == "wikipedia":
        # "Page: Mars\nSummary: Mars is..." blocks, one per page
        pages = re.findall(
            r"Page: (.+?)\nSummary: (.*?)(?=\n\nPage: |\Z)", text, flags=re.DOTALL)
        return [("Wikipedia", title.strip(),
                 "https://en.wikipedia.org/wiki/" + title.strip().replace(" ", "_"),
                 summary.strip(), "") for title, summary in pages]

    if tool == "search":
        # Plain text with no titles or links, so it's saved as one result
        return [("web search", "", "", text.strip(), "")]

    # The other search tools: results joined by ", snippet: " (same format sources.py reads)
    results = []
    for chunk in text.split(", snippet: "):
        title, link = _field("title", chunk), _field("link", chunk)
        if not title or not link:
            continue  # not a real result
        # The snippet is the text before ", title: ". The first chunk still starts with "snippet: ".
        snippet = chunk.split(", title: ")[0].removeprefix("snippet: ").strip()
        # Only news has a source name, so use the site name otherwise (like sources.py)
        source = _field("source", chunk) or urlparse(
            link).netloc.removeprefix("www.")
        published = _field("date", chunk)[:10]
        results.append((source, title, link, snippet, published))
    return results


def save(steps, message_id):
    """Saves every result from this turn's searches, linked to the answer they supported."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for action, output in steps:
        category = CATEGORY.get(action.tool)
        # Skip private tools (no category), failed searches, and results that came from the library
        # (saving those again would give old results a new date, so they would look fresh forever)
        if not category or is_failed(output) or str(output).startswith(MARK):
            continue
        query = _query_of(action)
        for source, title, link, snippet, published in parse(action.tool, str(output)):
            rows.append((message_id, action.tool, category, query,
                         source, title, link, snippet, published, now))
    database.add_to_library(rows)
    return len(rows)


def _is_fresh(collected_at, days):
    """True if the saved copy is younger than its category's limit. Code decides, not the model."""
    cutoff = (datetime.now() - timedelta(days=days)
              ).strftime("%Y-%m-%d %H:%M:%S")
    # Both dates are "YYYY-MM-DD HH:MM:SS" text, which compares correctly as text
    return collected_at >= cutoff


def _as_tool_text(tool, rows):
    """Turns saved rows back into the same text the tool gives, so sources.py and detail.py still works."""
    if tool == "wikipedia":
        return "\n\n".join(f"Page: {title}\nSummary: {snippet}" for _, title, _, snippet, _ in rows)
    if tool == "search":
        return rows[0][3]
    parts = []
    for source, title, link, snippet, published in rows:
        text = f"snippet: {snippet}, title: {title}, link: {link}"
        if published:
            text += f", date: {published}"
        if source:
            text += f", source: {source}"
        parts.append(text)
    return ", ".join(parts)


def with_library(tool, search):
    """
    Wraps a search tool so Al checks his library first:
    fresh copy -> reuse it, no web search
    old or no copy -> search the web
    old copy and the web search failed (offline) -> use the old copy, with a warning
    """
    days = REFRESH_DAYS[CATEGORY[tool]]

    def run(query):
        try:
            collected, rows = database.library_lookup(tool, str(query))
        except Exception:
            collected, rows = None, []

        if rows and _is_fresh(collected, days):
            return (f"{MARK}, collected {collected}. Use it like a normal search result.]\n"
                    + _as_tool_text(tool, rows))

        result = search(query)
        if rows and is_failed(result):
            return (f"{MARK}, collected {collected}. The live search failed, so this may be "
                    f"out of date. Tell the user that.]\n" + _as_tool_text(tool, rows))
        return result

    return run


def reused(steps):
    """For the footer: which tools answered from the library this turn, and from when."""
    notes = []
    for action, output in steps:
        text = str(output)
        if text.startswith(MARK):
            collected = re.search(
                r"collected (\d{4}-\d{2}-\d{2} \d{2}:\d{2})", text).group(1)
            old = ", may be out of date" if "may be out of date" in text.split("\n", 1)[
                0] else ""
            notes.append(f"{action.tool}, collected {collected}{old}")
    return notes


# TEST (uses test.db, never the real al.db)
if __name__ == "__main__":
    from types import SimpleNamespace as Action

    database.DB_FILE = database.DB_FILE.with_name("test.db")
    database.DB_FILE.unlink(missing_ok=True)
    database.setup()

    news = ("snippet: Japan is heading to Mars' moons., title: Japan Launches Mars Mission, "
            "link: https://example.com/japan, date: 2026-10-25T21:32:30+00:00, source: USA TODAY, "
            "snippet: Four crew members emerged after 378 days., title: Crew emerge, "
            "link: https://example.com/crew, date: 2026-11-02T21:32:30+00:00, source: Irish Examiner")
    wiki = "Page: Mars\nSummary: Mars is the fourth planet.\n\nPage: Mars mission\nSummary: Missions to Mars."
    steps = [
        (Action(tool="news_search", tool_input={
         "__arg1": "mars mission"}), news),
        (Action(tool="wikipedia", tool_input="mars"), wiki),
        (Action(tool="search", tool_input="mars weather"),
         "Mars is cold, about -60 C."),
        (Action(tool="search_chat", tool_input="mars"),
         "[time] main user: private chat"),   # not saved
        (Action(tool="news_search", tool_input="mars"),
         "News search failed just now. Try a different tool."),  # not saved
    ]
    # expect 5 (2 news + 2 wikipedia + 1 search)
    print(save(steps, message_id=7))

    conn = database.connect()
    for row in conn.execute("SELECT message_id, tool, category, query, source, title, link, snippet, published FROM library"):
        print(row)
    conn.close()
    # reuse. A fake web search that counts how often it really runs.
    calls = []

    def fake_news(query):
        calls.append(query)
        return "snippet: Brand new., title: New Artemis story, link: https://example.com/new"

    def offline_news(query):
        calls.append(query)
        return "News search failed just now. Try a different tool or tell the user."

    print("-- fresh copy")
    out = with_library("news_search", fake_news)(
        "Mars Mission ")   # same search, different case/spaces
    # expect 0 web calls, "[From Al's library, collected ..."
    print(len(calls), out.splitlines()[0][:45])
    # expect 0
    print(save(
        [(Action(tool="news_search", tool_input="Mars Mission "), out)], message_id=8))

    # Make the saved copy old: news only stays fresh for 1 day
    conn = database.connect()
    with conn:
        conn.execute("UPDATE library SET collected_at = '2026-01-01 09:00:00'")
    conn.close()

    print("-- old copy, online")
    out = with_library("news_search", fake_news)("mars mission")
    print(len(calls), out[:30])   # expect 1 web call, the new result
    print("-- old copy, offline")
    out = with_library("news_search", offline_news)("mars mission")
    # expect 2 calls, old copy with a warning
    print(len(calls), out.splitlines()[0])
    print(reused([(Action(tool="news_search", tool_input="mars mission"), out)]))
    print("-- never searched, offline")
    print(with_library("news_search", offline_news)(
        "jupiter")[:30])   # expect the failure text
    database.DB_FILE.unlink()
