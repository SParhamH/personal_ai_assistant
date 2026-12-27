"""
model.py - the one place that knows which AI model is used.
This file makes switching models easier and keeps everything organized.
"""

from dotenv import load_dotenv
from langchain_ollama import ChatOllama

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
