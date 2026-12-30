"""
database.py - Al's SQLite database for chats.
Prototype: The file, two tables, and test
"""

import sqlite3
from datetime import datetime
from pathlib import Path
from array import array

# Lives in memory/
DB_FILE = Path(__file__).parent / "memory" / "al.db"


def connect():
    """Opens the database file. SQLite creates it if it doesn't exist yet."""
    DB_FILE.parent.mkdir(exist_ok=True)
    return sqlite3.connect(DB_FILE)


def setup():
    """Makes the two tables if they are missing. Safe to run every time Al starts."""
    conn = connect()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        started TEXT NOT NULL)
        """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id INTEGER NOT NULL,
        role TEXT NOT NULL,
        reply_type TEXT NOT NULL DEFAULT 'normal',
        mode TEXT NOT NULL DEFAULT 'casual',
        verified INTEGER,
        content TEXT NOT NULL,
        time TEXT NOT NULL)
        """)
    conn.execute("""
    CREATE TABLE IF NOT EXISTS library (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        message_id INTEGER,
        tool TEXT NOT NULL,
        category TEXT NOT NULL,
        query TEXT NOT NULL,
        source TEXT,
        title TEXT,
        link TEXT,
        snippet TEXT NOT NULL,
        published TEXT,
        collected_at TEXT NOT NULL)
    """)
    # The meaning of each message, saved as numbers, for searching old chats
    conn.execute("""
    CREATE TABLE IF NOT EXISTS vectors (
        message_id INTEGER PRIMARY KEY,
        model TEXT NOT NULL,
        vector BLOB NOT NULL)  
""")

    conn.commit()
    conn.close()


def start_session(started, source_file=None):
    """Adds a new chat and returns its number."""
    conn = connect()
    cursor = conn.execute(
        "INSERT INTO sessions (started) VALUES (?)", (started,))
    conn.commit()
    session_id = cursor.lastrowid
    conn.close()
    return session_id


def add_message(session_id, role, content, time, reply_type="normal", mode="casual", verified=None):
    """
    Saves one message.
    role: 'user' or 'assistant'. 
    reply_type: 'normal' or 'expanded'. 
    mode: 'casual' or 'task'.
    verified: True (me), False (guest), or None (unknown, for old imported chats).
    """
    # SQLite has no True/False, so True -> 1, False -> 0
    if verified is not None:
        verified = int(verified)
    conn = connect()
    cursor = conn.execute(
        "INSERT INTO messages (session_id, role, reply_type, mode, verified, content, time) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (session_id, role, reply_type, mode, verified, content, time),
    )
    conn.commit()
    # Needs this to link library to its answer
    message_id = cursor.lastrowid
    conn.close()
    return message_id


def first_user_message():
    """The oldest thing the user ever said, as (content, time). None if nothing is saved yet."""
    conn = connect()
    row = conn.execute(
        "SELECT content, time FROM messages WHERE role = 'user' AND verified = 1 ORDER BY id LIMIT 1").fetchone()
    conn.close()
    return row


def session_messages(session_id):
    """Every message in one chat, in order, as (role, content) pairs."""
    conn = connect()
    rows = conn.execute(
        "SELECT role, content FROM messages WHERE session_id = ? ORDER BY id", (session_id,),).fetchall()
    conn.close()
    return rows


def last_messages(limit=40):
    """The main user's newest saved messages (verified = 1), oldest first, 
    as (session_id, time, role, content). session_id shows which chat each message came from."""
    conn = connect()
    rows = conn.execute(
        "SELECT session_id, time, role, content FROM messages WHERE verified = 1 "
        "ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    conn.close()
    # The query got them newest first, so flip them back into chat order
    return rows[::-1]


def search_messages(words, guests=False, limit=10):
    """
    Messages that contain every word, newest first, as (time, role, verified, session_id, content).
    guests=False: the main user's chats (verified = 1).
    guests=True: only guest chats (verified = 0).
    """
    # One "content LIKE ?" per word, joined with AND: "mars news" -> content LIKE ? AND content LIKE ?
    conditions = " AND ".join("content LIKE ?" for _ in words)
    who = "verified = 0" if guests else "verified = 1"
    # %mars% means "mars anywhere in the text". LIKE ignores upper/lowercase.
    values = [f"%{w}%" for w in words] + [limit]
    conn = connect()
    rows = conn.execute(
        f"SELECT time, role, verified, session_id, content FROM messages "
        f"WHERE {who} AND {conditions} ORDER BY id DESC LIMIT ?", values).fetchall()
    conn.close()
    return rows


def guest_messages(limit=5):
    """What guests wrote (verified = 0), oldest first, as (session_id, time, content)."""
    conn = connect()
    rows = conn.execute(
        "SELECT session_id, time, content FROM messages WHERE role = 'user' AND verified = 0 "
        "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return rows[::-1]


def add_to_library(rows):
    """
    Saves search results in the library. rows: a list of tuples in this order:
    (message_id, tool, category, query, source, title, link, snippet, published, collected_at)
    """
    if not rows:
        return
    conn = connect()
    # "with conn:" saves all rows together, or none if something fails
    with conn:
        conn.executemany(
            "INSERT INTO library (message_id, tool, category, query, source, title, link, "
            "snippet, published, collected_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.close()


def library_lookup(tool, query):
    """
    The newest saved copy of this exact search (same tool, same words, upper/lowercase ignored).
    Returns (collected_at, rows) with rows as (source, title, link, snippet, published), or (None, []) if Al never saved this search.
    """
    # Making everything lowercase
    same_search = "tool = ? AND lower(trim(query)) = lower(trim(?))"
    conn = connect()
    collected = conn.execute(
        f"SELECT MAX(collected_at) FROM library WHERE {same_search}", (tool, query)).fetchone()[0]
    if not collected:
        conn.close()
        return None, []

    # Only the newest copy, so two old searches are never mixed together
    rows = conn.execute(
        f"SELECT source, title, link, snippet, published FROM library "
        f"WHERE {same_search} AND collected_at = ? ORDER BY id", (tool, query, collected)).fetchall()
    conn.close()
    return collected, rows


def messages_without_vector(model, limit=50):
    """The main user's messages that this model hasn't turned into numbers yet, as (id, content).
    Very short ones like "ok" or "thanks" are left out, because they say nothing about a topic."""
    conn = connect()
    rows = conn.execute(
        "SELECT id, content FROM messages WHERE verified = 1 AND length(content) >= 15 "
        "AND id NOT IN (SELECT message_id FROM vectors WHERE model = ?) "
        "ORDER BY id LIMIT ?", (model, limit)).fetchall()
    conn.close()
    return rows


def add_vectors(model, rows):
    """Saves vectors. rows: a list of (message_id, vector)."""
    conn = connect()
    with conn:
        # array("f") packs the numbers tightly, about 3 KB per message.
        # REPLACE: if the model changes later, the new numbers take the place of the old ones.
        conn.executemany(
            "INSERT OR REPLACE INTO vectors (message_id, model, vector) VALUES (?, ?, ?)",
            [(message_id, model, array("f", vector).tobytes()) for message_id, vector in rows])
    conn.close()


def messages_with_vectors(model):
    """Every message that has numbers, as (time, role, session_id, content, vector)."""
    conn = connect()
    rows = conn.execute(
        "SELECT m.time, m.role, m.session_id, m.content, v.vector "
        "FROM vectors v JOIN messages m ON m.id = v.message_id "
        "WHERE v.model = ? AND m.verified = 1", (model,)).fetchall()
    conn.close()
    # Unpack the saved bytes back into numbers
    return [(*row[:4], array("f", row[4])) for row in rows]


# TEST
if __name__ == "__main__":
    # Test on a throwaway file, so the real al.db is never touched
    DB_FILE = DB_FILE.with_name("test.db")
    DB_FILE.unlink(missing_ok=True)

    # Step 1: tables
    setup()
    setup()  # a second run should change nothing
    conn = connect()
    tables = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
    print(tables)
    print([col[1] for col in conn.execute("PRAGMA table_info(sessions)")])
    print([col[1] for col in conn.execute("PRAGMA table_info(messages)")])
    conn.close()

    # Step 2: a chat and some messages
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    sid = start_session(now)
    print(sid)  # expect 1
    print(add_message(sid, "user", "hello Al", now, verified=True))  # expect 1
    add_message(sid, "assistant", "Good day, sir.", now, verified=True)
    add_message(sid, "assistant", "According to PRIMETIMER...", now,
                reply_type="expanded", mode="task", verified=True)
    add_message(sid, "user", "an old imported message",
                now)  # verified left empty

    conn = connect()
    for row in conn.execute("SELECT id, role, reply_type, mode, verified FROM messages"):
        print(row)
    conn.close()

    # Step 3: reading back
    print(first_user_message())   # expect ('hello Al', '<the time>')
    print(session_messages(sid))
    print(last_messages(20))  # expect only the 3 verified rows, oldest first
    print(last_messages(2))   # expect the newest 2 of them
    add_message(sid, "user", "guest asks about Mars", now, verified=False)
    # expect [] (only a guest said it)
    print(search_messages(["mars"]))
    print(search_messages(["mars"], guests=True))  # expect the guest row
    # expect [] (unknown rows are left out)
    print(search_messages(["imported"]))
    # expect the PRIMETIMER row (LIKE ignores case)
    print(search_messages(["primetimer"]))
    print(search_messages(["mars", "hello"]))  # expect [] (no row has both)
    print(guest_messages())                    # expect only the guest row

    # Clean up: always the very last line
    DB_FILE.unlink()
