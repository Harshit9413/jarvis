"""Human approval for risky actions (sending email, overwriting a file).

The answer comes from the person at the keyboard or microphone, collected by main.py.
It never passes through the AI, so the AI cannot approve its own actions.
"""
_asker = None


def set_asker(function) -> None:
    """`function(question: str) -> bool` asks the human. main.py installs it at startup."""
    global _asker
    _asker = function


def ask(question: str) -> bool:
    """True only if the human explicitly said yes. With no asker installed (tests, scripts) the answer is no."""
    return bool(_asker and _asker(question))
