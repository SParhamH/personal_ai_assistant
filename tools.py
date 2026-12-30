# Wikipedia
import os
import wikipedia
from dotenv import load_dotenv

from langchain_community.tools import (
    WikipediaQueryRun,
    DuckDuckGoSearchRun,
    DuckDuckGoSearchResults,
)
from langchain_community.utilities import WikipediaAPIWrapper, DuckDuckGoSearchAPIWrapper
from langchain_core.tools import Tool

from chat_search import search_chat, recent_guest_messages
from log import log
import identity
import library
import time
import requests
import ast
import math
import operator

# Longest search result Al reads, in characters (about 750 tokens).
# One very long result can fill his context and leave no room for the answer.
MAX_RESULT = 3000


def safe(func, name):
    """Wraps a search so a failure becomes a message the agent can read, not a crash.
    Tries once more after a short wait, and saves the real error in logs/errors.log."""
    def run(query):
        for attempt in (1, 2):
            try:
                result = func(query)
                # Not an error, but worth knowing when checking why searches "fail"
                if not str(result).strip() or str(result).startswith("No good"):
                    log.warning(f"{name} found nothing | query: {query!r}")
                return str(result)[:MAX_RESULT]
            except Exception as e:
                log.warning(
                    f"{name} failed (try {attempt}) | query: {query!r} | {type(e).__name__}: {e}")
                if attempt == 1:
                    # a short wait helps with brief network problems
                    time.sleep(2)
        return f"{name} failed just now. Try a different tool or tell the user."
    return run


# General web search
# search = DuckDuckGoSearchRun()

# US English results. The default worldwide region ("wt-wt") once made the search
# library try a Wikipedia address that doesn't exist (wt.wikipedia.org).
ddg = DuckDuckGoSearchAPIWrapper(region="us-en")
search = DuckDuckGoSearchRun(api_wrapper=ddg)

search_tool = Tool(
    name="search",
    func=library.with_library("search", safe(search.run, "Web search")),
    description="Search the web for current information, prices, local info, or when trusted sources are not enough.",
)


# Wikipedia
# Load .env here too: main.py imports tools.py before calling load_dotenv()
load_dotenv()

# Each user sets their own name in .env, so they get their own Wikipedia limit
user_agent = os.getenv("WIKI_USER_AGENT")
if user_agent:
    wikipedia.set_user_agent(user_agent)
else:
    print("Tip: add WIKI_USER_AGENT to your .env file, or Wikipedia may limit your searches.")


api_wrapper = WikipediaAPIWrapper(top_k_results=2, doc_content_chars_max=1000)
wikipedia_search = WikipediaQueryRun(api_wrapper=api_wrapper)
wiki_tool = Tool(
    name="wikipedia",
    func=library.with_library("wikipedia", safe(
        wikipedia_search.run, "wikipedia")),
    description="Look up general background on a topic. Good for an overview, but not final proof for important claims.",
)

# News
# time="w": only the past week. The default is the past year, so old stories got in.
ddg_news = DuckDuckGoSearchAPIWrapper(region="us-en", time="w")
news_search = DuckDuckGoSearchResults(
    api_wrapper=ddg_news, backend="news", num_results=8)
news_tool = Tool(
    name="news_search",
    func=library.with_library("news_search", safe(
        news_search.run, "News search")),
    description="Search recent news. Use for current events and breaking news. Results include the source and date.",
)

# Trusted-source search (one search, limited to certain sites)
results_search = DuckDuckGoSearchResults(api_wrapper=ddg, num_results=5)


def make_site_search(name, description, sites):
    """Builds a search tool that only looks at the given sites."""
    site_filter = " OR ".join(f"site:{s}" for s in sites)

    def run(query):
        return results_search.run(f"{query} ({site_filter})")

    return Tool(name=name, func=library.with_library(name, safe(run, name)), description=description)


# Academic search
academic_tool = make_site_search(
    name="academic_search",
    description="Search academic sources (PubMed, arXiv preprints, Semantic Scholar, google scholar). Use for research and scientific questions. arXiv papers are not always peer-reviewed.",
    sites=["pubmed.ncbi.nlm.nih.gov", "arxiv.org",
           "semanticscholar.org", "scholar.google.com"],
)

# Goverment official search
government_tool = make_site_search(
    name="government_search",
    description="Search official US government sites (CDC, FDA, NIST, CISA, FBI, FTC, laws, public health, official guidance).",
    sites=["gov"],
)

# Education search
education_tool = make_site_search(
    name="education_search",
    description="Search university and educational sites. Use for learning material and school-friendly explanations.",
    sites=["edu", "khanacademy.org"],
)

# Collection of the trusted sources
trusted_tool = make_site_search(
    name="trusted_search",
    description="Search a mix of trusted sources (government, universities, WHO, Britannica, AP, Reuters, BBC, The New York Times). Use for general factual questions.",
    sites=["gov", "edu", "who.int", "britannica.com",
           "apnews.com", "reuters.com", "bbc.com", "nytimes.com"],
)

# Code search
code_tool = make_site_search(
    name="code_search",
    description="Search programming documentation and technical sources (Python docs, MDN, Microsoft Learn, SQLite, LangChain docs, PyPI, Real Python, Stack Overflow, GitHub). Use for library, API, error, or version questions. Prefer official docs over Stack Overflow.",
    sites=[
        "docs.python.org", "developer.mozilla.org", "learn.microsoft.com",
        "sqlite.org", "docs.langchain.com", "pypi.org",
        "realpython.com", "stackoverflow.com", "github.com", "ollama.com",
    ],
)


def guarded_chat_search(query):
    """Past chats belong to Parham. A guest gets a polite 'no' instead of results."""
    if not identity.is_verified():
        return ("Past chats are private. You cannot search them until Parham is verified. "
                "Tell the user politely that you can't do that right now.")
    return search_chat(query)


def guarded_guest_messages(query):
    """Guest messages are private too. Only the verified main user see them."""
    if not identity.is_verified():
        return ("Past chats are private. You cannot see them until the main user is verified. "
                "Tell the user politely that you can't do that right now.")
    return recent_guest_messages(query)


# Seach chat
chat_tool = Tool(
    name="search_chat",
    func=safe(guarded_chat_search, "Chat search"),
    description="Search the user's earlier chats by meaning. The input is what to look for, in a few words."
)


# Guest messages
guest_tool = Tool(
    name="guest_messages",
    func=safe(guarded_guest_messages, "Guest messages"),
    description="Shows the latest messages from guests (people who were not verified). Use only when the user asks what a guest, or an unverified person, said."
)

# Version search: asks the official source for the exact number, because search snippets are often old
# Ollama and VS Code are apps, so their versions are on GitHub. Python packages are on PyPI.
GITHUB_APPS = {"ollama": "ollama/ollama", "vscode": "microsoft/vscode"}


def latest_version(name):
    name = name.strip().lower().replace("vs code", "vscode")

    if name in GITHUB_APPS:
        url = f"https://api.github.com/repos/{GITHUB_APPS[name]}/releases/latest"
    else:
        url = f"https://pypi.org/pypi/{name}/json"

    reply = requests.get(url, timeout=10)
    if reply.status_code == 404:
        # "No good" tells the rest of the code that this search found nothing
        return f"No good result for '{name}'. Use the search tool instead."
    reply.raise_for_status()   # any other problem: safe() logs it and tries again
    data = reply.json()

    if name in GITHUB_APPS:
        version, date, link = data["tag_name"], data["published_at"], data["html_url"]
    else:
        version, date = data["info"]["version"], data["urls"][0]["upload_time"]
        link = f"https://pypi.org/project/{name}/"

    # Same format as the other searches, so /sources and "tell me more" work with it
    return (f"snippet: The latest version of {name} is {version}, released on {date[:10]}., "
            f"title: {name} {version}, link: {link}, date: {date}")


version_tool = Tool(
    name="latest_version",
    func=safe(latest_version, "Version lookup"),
    description="Get the exact latest version of a Python package, or of Ollama or VS Code. The input is only the name, like: langchain"
)

# Calculator: the model guesses at math, Python doesn't
_MATH = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
         ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
         ast.USub: operator.neg, ast.UAdd: operator.pos}


def calculate(text):
    """Works out one math expression. It only allows numbers, + - * / // % ** and sqrt(),
    so nothing else can run (never use eval() for this)."""
    def work_out(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _MATH:
            left, right = work_out(node.left), work_out(node.right)
            if isinstance(node.op, ast.Pow) and (abs(left) > 1_000_000 or abs(right) > 100):
                raise ValueError("too big")   # a huge power would freeze Al
            return _MATH[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _MATH:
            return _MATH[type(node.op)](work_out(node.operand))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "sqrt" and len(node.args) == 1:
            return math.sqrt(work_out(node.args[0]))
        raise ValueError("not allowed")

    clean = text.replace("^", "**").replace("×",
                                            "*").replace("÷", "/").replace(",", "").strip(" =?")
    try:
        return f"{text} = {work_out(ast.parse(clean, mode='eval').body)}"
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError) as e:
        return f"Could not calculate '{text}' ({e}). Write it with numbers only, like 17 * 23."


calculator_tool = Tool(
    name="calculator",
    func=calculate,
    description="Work out exact math. The input is only numbers and symbols, like: 17 * 23, or (120 - 15) / 100, or sqrt(144)"
)

# The list to pass to create_tool_calling_agent and AgentExecutor
tools = [
    search_tool,
    wiki_tool,
    news_tool,
    academic_tool,
    government_tool,
    education_tool,
    trusted_tool,
    calculator_tool,
    code_tool,
    version_tool,
    chat_tool,
    guest_tool,
]

# Planning to add weather, traffic, location
