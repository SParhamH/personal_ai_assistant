import database


# Who wrote a row, from its verified column
WHO = {1: "main user", 0: "guest", None: "unknown"}


def search_chat(keyword: str) -> str:
    """Finds past messages in the database that contain all the important words."""
    # Lowercase, split into words
    # Skip tiny words like "of" and "the"
    # If every word was small (like "dog"), keep them all so we still have something to search for.
    all_words = keyword.lower().split()
    words = [w for w in all_words if len(w) > 3] or all_words

    # An empty search
    if not words:
        return "No keyword was given."

    rows = database.search_messages(words)
    if not rows:
        return f"No past messages mention '{keyword}'."

    lines = []
    for time, role, verified, session_id, content in rows:
        # A user row is labled by who wrote it, an answer by who Al was talking to
        who = WHO[verified] if role == "user" else f"Al (to {WHO[verified]})"
        # Cut long answers to 300 characters so one big reply doesn't flood the results
        lines.append(f"[{time}, chat {session_id}] {who}: {content[:300]}")
    return "\n".join(lines)


def recent_guest_messages(query=""):
    """The newest guest messages as text. query is ignored: it's always the latest few."""
    rows = database.guest_messages()
    if not rows:
        return "No guest messages are saved."
    lines = [f"[{time}] guest: {content[:300]}" for time, content in rows]
    return "Most recent messages from guests (unverified people):\n" + "\n".join(lines)


# TEST (only reads the database, never changes it)
if __name__ == "__main__":
    print(search_chat("mars news"))
    print("-----")
    print(search_chat("zebra"))   # expect "No past messages mention 'zebra'."
    print("-----")
    print(recent_guest_messages())
