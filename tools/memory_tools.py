"""Tools that let the AI save or drop facts about the user (name, preferences). Text only: nothing here runs.

Saving needs the human's yes: a fact is put into every later prompt, so a web page or a file must not be able to make
the AI store an instruction for itself."""
from tools import confirm

_memory = None


def use(memory) -> None:
    """agent.Jarvis installs its Memory here at startup."""
    global _memory
    _memory = memory


def remember(fact: str) -> str:
    topic, sep, value = fact.partition(":")
    if not sep:
        return "Give the fact as 'topic: value', e.g. 'name: Harish'."
    if not confirm.ask(f"Save to memory: {topic.strip()}: {value.strip()}?"):
        return "Not saved: you declined."
    try:
        _memory.remember(topic, value)
    except ValueError as error:
        return f"Not saved: {error}."
    return f"Saved to memory: {topic.strip()}: {value.strip()}"


def forget(fact: str) -> str:
    topic = fact.partition(":")[0]
    return f"Forgot '{topic.strip()}'." if _memory.forget(topic) else f"Nothing remembered about '{topic.strip()}'."
