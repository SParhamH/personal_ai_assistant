from dotenv import load_dotenv
from pydantic import BaseModel
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage
from langchain_classic.agents import create_tool_calling_agent, AgentExecutor
from datetime import datetime

from prompts import SYSTEM_PROMPT
from model import llm_think, ask_llm, MODEL_NAME, MODEL_PROVIDER
from chat_mode import is_casual, casual_reply, asks_to_search
from chat_search import what_user_said
import identity
from sources import sources_from
from detail import expand, results_text, is_failed
from tools import tools
from log import log
from ollama import ResponseError
import personal_memory as pm
import database
import library
import traceback
import re

load_dotenv()


# Set to True to see the agent's thought process and the raw AI reply
DEBUG = True


# How many saved messages Al sees from earlier chat (user + answer)
# Older ones stay in the database, and search_chat can find them.
HISTORY_LIMIT = 10


# How many of the newest messages the research path sees.
# A long chat would fill the context and leave no room for search results.
HISTORY_FOR_TASKS = 12


def report_error(what):
    """Saves the full error in logs/errors.log. Also prints it when DEBUG is on."""
    log.exception(what)
    if DEBUG:
        traceback.print_exc()


# Specify all of the fields as output from LLM
class Response(BaseModel):
    topic: str
    summary: str
    details: str = ""
    sources: list[str]
    tools_used: list[str]


# Set up the parser (the model itself lives in model.py)
parser = PydanticOutputParser(pydantic_object=Response)


# Prompt template
prompt = ChatPromptTemplate.from_messages(
    [
        ("system", SYSTEM_PROMPT + """
        Right now it is {today}, the user's local time. Answer time and date questions from this without searching, and use it to tell if dates you read about are past or future.
{personal_memory}"""),
        ("placeholder", "{chat_history}"),
        ("human", "{query}"),
        ("placeholder", "{agent_scratchpad}"),
    ]
).partial(format_instructions=parser.get_format_instructions(),
          model_name=MODEL_NAME,
          model_provider=MODEL_PROVIDER)

# Tools that agent can call
agent = create_tool_calling_agent(
    llm=llm_think,   # thinks before choosing tools; casual chat still uses llm
    prompt=prompt,
    tools=tools
)

# Agent excutor
# verbose is for asking agent to show its work
# return_intermediate_steps return the tools the agent really called, so we can check its claims
agent_executor = AgentExecutor(
    agent=agent, tools=tools, verbose=DEBUG, max_iterations=5, return_intermediate_steps=True)

# Added to the question when he was asked to search but didn't
MUST_SEARCH = "\n(Use a search tool for this now. Do not answer from memory.)"


def ask_agent(inputs):
    """Runs the agent. Sometimes the model writes a broken tool call and Ollama returns an error.
    Asking again usually works, so try up to 3 times."""
    for attempt in (1, 2, 3):
        try:
            reply = agent_executor.invoke(inputs)
            # He was asked to search but answered from memory: ask once more, clearly
            if asks_to_search(inputs["query"]) and not reply.get("intermediate_steps"):
                reply = agent_executor.invoke(
                    {**inputs, "query": inputs["query"] + MUST_SEARCH})
            return reply
        except ResponseError as e:
            log.warning(f"Broken tool call, try {attempt} | {e}")
            if attempt == 3:
                raise


# Chat history and searching old chats
# AI has no memory, so we resend this every turn
chat_history = []

# The last saved chat is kept aside. It is only given to the AI once Parham is verified.
old_history = []

# past_chats = list_sessions()
# if past_chats:
#     old_chat = load_json(past_chats[0])

#     # Check the last 20 messages only
#     # Add each message once, as the right type.
#     for m in old_chat["messages"][-20:]:
#         if m["role"] == "user":
#             old_history.append(HumanMessage(content=m["content"]))
#         else:
#             old_history.append(AIMessage(content=m["content"]))


# Make the tables if they are missing
database.setup()


# A note goes in front of each earlier chat, so Al can tell the chats apart
current_chat = None
for sid, time, role, content in database.last_messages(HISTORY_LIMIT):
    if sid != current_chat:
        current_chat = sid
        old_history.append(SystemMessage(
            content=f"--- Earlier chat #{sid}, {time[:16]} ---"))
    if role == "user":
        old_history.append(HumanMessage(content=content))
    else:
        old_history.append(AIMessage(content=content))


# This chat gets its own number in the database
started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
session_id = database.start_session(started)


def save_turn(query, answer, mode, reply_type="normal"):
    """Saves one question + answer in chat_history and the database."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    chat_history.append(HumanMessage(content=query))
    chat_history.append(AIMessage(content=answer))

    try:
        # Read who is talking now, so a chat that switches from guest to main user is labeled right
        verified = identity.is_verified()
        database.add_message(session_id, "user", query, now,
                             mode=mode, verified=verified)
        # Return the answer's id. Step 5 links search results to it.
        return database.add_message(session_id, "assistant", answer, now,
                                    reply_type=reply_type, mode=mode, verified=verified)
    except Exception:
        # A locked or broken database must not close the chat
        report_error("Saving the turn failed")
        print("[Warning] This turn couldn't be saved. The chat will keep going.")
        return None


def without_repeats(history, query):
    """ Leaves out earlier times the user sent this same message, and Al's reply to it. 
    Otherwise Al copies his old answer word for word instead of thinking again."""
    same = query.lower().strip(" .!?")
    kept, skip_reply = [], False
    for m in history:
        if m.type == "human":
            skip_reply = m.content.lower().strip(" .!?") == same
        if not (skip_reply and m.type in ("human", "ai")):
            kept.append(m)
    return kept

# Check if memory fails


def careful(func, *args, default=None):
    """Runs a memory or identity step. If it fails, warn and keep chatting."""
    try:
        return func(*args)
    except Exception:
        report_error(f"Memory step failed: {func.__name__}")
        print("[Warning] A memory step failed, so it was skipped.")
        return default


# Math and equation
def fix_backslashes(text):
    """Math like \\frac or a lone \\ breaks JSON. Doubles every backslash that isn't a real JSON escape."""
    return re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', text)


# Helper
def parse_response(text):
    """Turn the AI's reply into a Response. Returns None if it isn't valid JSON."""
    # Try the full text, then just the {...} part (the AI sometimes writes text before the JSON)
    start, end = text.find("{"), text.rfind("}")
    candidates = [text]
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])

    for candidate in candidates:
        # Try it as it is, then with the math backslashes fixed
        for attempt in (candidate, fix_backslashes(candidate)):
            try:
                return parser.parse(attempt)
            except Exception:
                pass
    return None


# Old summery: the rest of the answer that is not in the summary (steps, explanation, examples). Keep every explanation. Only write "No more details." if the summary already covers everything.
def rewrite_as_json(text, question):
    # The model needs the question too, or it can't tell which part of the answer matters
    prompt = f"""Rewrite the answer below as JSON. Change only the structure. Do not add new facts.
- topic: a short topic name.
- summary: a short, direct answer to the question, taken from the answer below. It must make sense on its own: keep every name, number and date the question asks for. If the question asks for a list, keep the whole list. Otherwise use 1 or 2 sentences. If the answer says the question is based on a mistake, say that first.
- details: everything else (steps, explanation, examples). If there is nothing else, write "No more details."
- sources: source names that appear in the answer, otherwise ["No external sources used"].
- tools_used: []

{parser.get_format_instructions()}

Question:
{question}

Answer:
{text}"""
    try:
        return parse_response(ask_llm(prompt))
    except Exception:
        # The AI failed: show the raw answer instead
        return None


# Helper to keep the code if the answer needs rewriting
def put_code_back(summary, source):
    """If the full text has code blocks but the short answer lost them, put them back in front."""
    if "```" in summary:
        return summary
    blocks = re.findall(r"```.*?```", source, flags=re.DOTALL)
    return "\n".join(blocks + [summary])


def has_more(details):
    """True if the full answer says more than the short one."""
    return bool(details) and details.strip(" .").lower() != "no more details"


EXIT_WORDS = ["goodbye", "bye", "exit", "quit"]


# Messages that show the full answer from the last reply
MORE_WORDS = ["tell me more", "more", "more details"]

# "tell me more" turns into this when the last answer had no search results
MORE_SEARCH = "search for more information about: "

# Replies up to this many characters (about 3 or 4 sentences) are shown as they are, with no rewrite
SHORT_REPLY = 400

# The full answer from the last reply, shown on "tell me more"
last_details = ""


# True if Al's last answer came from the research (task) path. Questions after it are follow-ups.
last_was_task = False


# Sources found by the last search tools. "/sources" prints them.
last_sources = []

# What the last answer and the last sources are about. They can differ,
# because an answer without a search keeps the older sources.
last_topic = ""
sources_topic = ""

# What the last research turn found. "tell me more" uses these.
last_question = ""
last_short = ""
last_results = ""


def earlier_chats(query):
    """The newest messages from earlier chats, as plain text for the system prompt."""
    lines = []
    for m in without_repeats(old_history, query):
        who = {"human": "User: ", "ai": "Al "}.get(
            m.type, "")  # a chat title has no name
        lines.append(who + m.content[:500])
    if not lines:
        return ""
    return ("Messages from EARLIER chats, for background only. They are not part of this chat:\n"
            + "\n".join(lines))


# A question about the user himself: "what is my dog's name?", "what car do I drive?"
ABOUT_ME = re.compile(r"\b(my|mine|i|me)\b", re.IGNORECASE)


def old_facts(query):
    """For a question about the user, finds what he said before. This runs in code, so Al can't forget to look."""
    is_question = query.strip().endswith("?") or pm.QUESTION_START.match(query)
    if is_question and ABOUT_ME.search(query):
        return careful(what_user_said, query, default="")
    return ""


def memory_for(query):
    """Says who is talking. Main user's memories are only added when he is verified."""
    if identity.is_verified():
        marked = "[secret word]" in query
        memories = careful(pm.build_memory_prompt, query, default="")
        return "\n\n".join([identity.who_line(True, marked), memories, earlier_chats(query), old_facts(query)])
    return identity.who_line(False)


# Give the memory system a way to talk to the AI
# Count today as an active day, archive old memories, and get any notices
memory_notices = careful(pm.setup, ask_llm, default="")

# Chat structure
print("\nAssistant: Good day.")
print("(Type 'goodbye' to end, /sources for sources, or /help for memory commands.)")


# Memory notices include memory text, so they're shown only after main user verifies
try:
    while True:
        query = input("\nYou: ").strip()

        # Empty input
        if not query:
            continue

        # Look for the secret name. The cleaned message hides it from the AI and the chat files.
        found, query = careful(identity.check, query, default=(False, query))
        if found and not identity.is_verified():
            identity.set_verified(True)
            # Earlier chats, then this chat (unverified messages are labeled)
            chat_history.clear()
            last_question = last_details = last_results = ""
            print("[Identity] Recognized. Personal mode is on.")

        if memory_notices:
            print(f"[Memory] {memory_notices}")
            memory_notices = ""

        # Only the secret word and a greeting
        if found and identity.is_bare_greeting(query):
            print(f"\nAssistant: {identity.greeting()}")
            continue

        # "tell me more" shows the saved full answer, or searches if nothing was saved
        if query.lower().strip(" !.?") in MORE_WORDS:
            fuller = None
            if last_results:

                if DEBUG:
                    print("[DEBUG] Saved results: ", last_results)

                # mode's keyword only for a verified user. A guest gets none.
                fuller = expand(last_question, last_results,
                                mode=identity.is_verified())
            if fuller:
                print(f"\nTopic: {last_topic}")
                print(f"Assistant: {fuller}")
                print("(From the saved search results)")
                save_turn(query, fuller, "task", reply_type="expanded")
                continue
            elif has_more(last_details):
                print(f"\nTopic: {last_topic}")
                print(f"Assistant: {last_details}")
                print("(From the model's own notes, not from saved search results)")
                save_turn(query, last_details, "task", reply_type="expanded")
                continue
            elif last_question:
                # He answered without searching, so there is nothing saved. Look it up now.
                query = MORE_SEARCH + last_question.removeprefix(MORE_SEARCH)
            else:
                print("\nAssistant: I'm afraid I have nothing more to add.")
                continue

        # "/sources" shows where the last research came from, with no new AI call
        if query.lower().strip() == "/sources":
            if last_sources:
                print(f"\nTopic: {sources_topic}")
                print("Sources found by the last search:")
                for i, line in enumerate(last_sources, 1):
                    print(f"    {i}. {line}")
            else:
                print(
                    "\nNo sources yet. I only list them when a search tool found some.")
            continue

        # "/guests" shows what guests said, only for the main user, with no AI call
        if query.lower().strip() == "/guests":
            if not identity.is_verified():
                print("\nAssistant: I'm afraid that's private.")
            else:
                rows = database.guest_messages()
                if rows:
                    print("\nRecent guest messages:")
                    for session_id, time, content in rows:
                        print(f"    [chat {session_id}, {time}] {content}")
                else:
                    print("\nNo guest messages saved yet.")
            continue

        if query.startswith("/"):
            # /memories, /forget, /undo... all touch main user's memory
            if not identity.is_verified():
                print("\nAssistant: I'm afraid those commands are private.")
                continue
            print(careful(pm.handle_command, query)
                  or "Unknown command. Type /help to see the memory commands.")
            continue

        if query.lower().strip(" !.") in EXIT_WORDS:

            # The review shows Parham's memory suggestions, so only he sees it
            if identity.is_verified():
                # Review what the memory noticed before closing
                print(careful(pm.review, default="") or "")

            print("Assistant: Until next time.")
            break

        # "Remember ..." in a normal sentence is saved right away
        # # Only main user's "remember ..." messages are saved
        memory_notice = careful(
            pm.handle_message, query) if identity.is_verified() else None
        if memory_notice:
            print(f"[Memory] {memory_notice}")

        # Al's last real reply (the newest message may now be a system note)
        last_reply = next((m.content for m in reversed(
            chat_history) if m.type == "ai"), "")
        if is_casual(query, last_reply, last_was_task):
            if DEBUG:
                print("[DEBUG] mode: casual")
            try:
                answer = casual_reply(
                    query,
                    without_repeats(chat_history, query),
                    memory_for(query),
                    datetime.now().strftime("%A, %B %d, %Y, %I:%M %p")
                )
            except Exception as e:
                report_error("Casual reply failed")
                print(
                    f"\nAssistant: Something went wrong, please try again. ({type(e).__name__})")
                continue

            print(f"\nAssistant: {answer}")
            last_was_task = False

            save_turn(query, answer, "casual")

            if identity.is_verified() and not memory_notice:
                careful(pm.note_message, query)
            continue

        # Send the question plus everything said so far
        try:
            raw_response = ask_agent(
                {"query": query, "chat_history": without_repeats(chat_history, query)[-HISTORY_FOR_TASKS:],
                 "today": datetime.now().strftime("%A, %B %d, %Y, %I:%M %p"),
                 "personal_memory": memory_for(query),
                 }
            )
        except Exception as e:
            # Problem - No internet, API error, or a tool crash
            report_error("Agent call failed")
            if "Connect" in type(e).__name__:
                # No internet: the model (OpenAI for now) can't be reached
                print(
                    "\nAssistant: I can't reach my model right now. Please check the internet connection.")
            else:
                print(
                    f"\nAssistant: Something went wrong, please try again. ({type(e).__name__})")
            continue

        # OpenAI returns a string, Claude return a list
        # This is for more testing, should remove one later
        output = raw_response.get("output")
        if isinstance(output, list):
            output = output[0]["text"]

        # Al used all his steps, or his context got full, before he could answer.
        # The search results are still here, so answer from them instead of giving up.
        if "Agent stopped due to" in str(output) or not str(output).strip():
            found = results_text(raw_response.get("intermediate_steps", []))
            output = expand(
                query, found, mode=identity.is_verified()) if found else None
            if not output:
                print("\nAssistant: That one didn't work. Please ask me again.")
                continue

        if DEBUG:
            print("\n[DEBUG] Raw reply:", output)

        # The tools that the agent called. We trust this over what the AI says it used.
        steps = raw_response.get("intermediate_steps", [])
        tools_called = [action.tool for action,
                        out in steps if not is_failed(out)]
        failed_tools = [action.tool for action, out in steps if is_failed(out)]

        last_was_task = True

        structured_response = parse_response(output)
        # If the AI skips the JSON format, keep its plain reply so the code isn't lost
        plain_text = ""
        if not structured_response:
            plain_text = output
            if len(output) <= SHORT_REPLY and not output.strip().startswith("{"):
                # Already short: show Al's own words. This keeps his voice and saves a model call.
                structured_response = Response(
                    topic=query, summary=output.strip(), sources=[], tools_used=[])
            else:
                # Long: ask once for a short version and a full version
                structured_response = rewrite_as_json(output, query)

        if structured_response:
            # The rewrite can drop code blocks, so put them back before the short answer
            answer = put_code_back(
                structured_response.summary, plain_text or structured_response.details)
            # Keep the full answer for "tell me more"
            last_details = structured_response.details
            print(f"\nAssistant: {answer}")
        else:
            if output.strip().startswith("{"):
                # Still broken JSON: don't show the raw format or save it as an answer
                print(
                    "\nAssistant: I'm afraid my answer came out unclear. Could you ask that once more?")
                continue
            answer = output
            last_details = ""
            print("\nAssistant:", answer)
            print(
                "(Note: this answer was not in the expected format, so there is no short and full version.)")

        # Keep what the tools found, so "tell me more" can use it
        last_question = query
        last_topic = structured_response.topic if structured_response else query
        last_short = answer
        last_results = results_text(raw_response.get("intermediate_steps", []))

        # Sources come from the tool results, not from the AI
        new_sources = sources_from(raw_response.get("intermediate_steps", []))
        if new_sources:
            last_sources = new_sources
            sources_topic = last_topic

        # Show which tools really ran, whether or not the JSON worked
        if tools_called:
            # dict.fromkeys removes repeats but keeps the order
            tools_text = ", ".join(dict.fromkeys(tools_called))
            hint = f" | {len(new_sources)} sources found, type /sources" if new_sources else ""
            print(f"(Tools used: {tools_text}{hint})")
        else:
            print("(No tools used: this answer comes from the model's own knowledge.)")

        # Searches answered from Al's library instead of the web (code decides, so this is always true)
        from_library = library.reused(steps)
        if from_library:
            print(
                f"(From Al's library, not a new search: {'; '.join(from_library)})")

        # Searches that returned an error, so a weak answer is not a mystery
        if failed_tools:
            print(
                f"(Searches that failed: {', '.join(dict.fromkeys(failed_tools))})")

        if has_more(last_details):
            print('(Say "tell me more" for the full answer.)')

        answer_id = save_turn(query, answer, "task")

        # Save what the search tools found in Al's library, linked to this answer
        try:
            saved = library.save(raw_response.get(
                "intermediate_steps", []), answer_id)
            if DEBUG:
                print(f"[DEBUG] {saved} results saved to the library")
        except Exception:
            # Saving to the library must never break the chat
            report_error("Library save failed")

        # Collect this message so the AI can look for things worth remembering.
        # Skipped when it was already saved as a "remember" request.
        if identity.is_verified() and not memory_notice:
            careful(pm.note_message, query)

except KeyboardInterrupt:
    print("\nChat ended.")
