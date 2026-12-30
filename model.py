"""
model.py - the one place that knows which AI model is used.
This file makes switching models easier and keeps everything organized.
"""

from dotenv import load_dotenv
from langchain_ollama import ChatOllama

import ollama

# Load .env here. The API key must exist before the model is created
load_dotenv()


# The one place the model is chosen. The prompt reads these too, so the assistant always knows which model it runs on.
# The model runs on this computer through Ollama (no internet, no API key).
MODEL_PROVIDER = "Ollama"
MODEL_NAME = "qwen3.5:9b"


# How much text the model can see at once (prompt + memory + chat history + tools).
# Ollama's default is small (about 4K), so Al's long prompt would get cut off.
CONTEXT_SIZE = 8192


# Model that is used
# Conversation and the agent: a little variety sounds more natural
# reasoning=False: no "thinking" step, so answers come faster on the laptop
llm = ChatOllama(model=MODEL_NAME, temperature=0.5,
                 num_ctx=CONTEXT_SIZE, reasoning=False)

# Jobs that need the same answer every time: CHAT/TASK check, memory JSON, rewrites, "tell me more"
llm_strict = ChatOllama(model=MODEL_NAME, temperature=0,
                        num_ctx=CONTEXT_SIZE, reasoning=False)

# Research questions: think first, then pick tools and read the results.
# Slower, so only the task path (the agent) uses it.
llm_think = ChatOllama(model=MODEL_NAME, temperature=0.5,
                       num_ctx=CONTEXT_SIZE, reasoning=True)


# Function that memory can use to talk to the AI
def ask_llm(text):
    """A plain AI call for the memory system (no tools, no chat history)."""
    content = llm_strict.invoke(text).content
    # Some models return a list of parts instead of a string
    if isinstance(content, list):
        content = "".join(p.get("text", "")
                          for p in content if isinstance(p, dict))
    return content


# A small second model. It can't chat. It only turns text into numbers (a "vector"), and texts with a similar meaning get similar numbers.
EMBED_MODEL = "embeddinggemma-2:270m"

# This model was trained with these prefixes, so it knows what is a questions and what is saved text
EMBED_QUESTION = "task: search result | query: "
EMBED_TEXT = "title: none | text: "


def embed(texts, prefix=EMBED_TEXT):
    """Turns a list of texts into a list of vectors."""
    reply = ollama.embed(
        model=EMBED_MODEL,
        # Very long messages are cut. The start is enough to know what they are about.
        input=[prefix + t[:2000] for t in texts],
        # use the CPU, so the main model keeps the graphics card
        options={"num_gpu": 0},
        keep_alive="10m"
    )
    return reply["embeddings"]
