"""Tools that open web pages in your default browser. Only approved http(s) URLs."""
import webbrowser
from urllib.parse import quote_plus

from config import WEBSITES


def _open(url: str, label: str) -> str:
    try:
        opened = webbrowser.open(url)  # asks the OS to open the URL; it can't see the page
    except Exception as error:
        return f"Could not open website: {error}"
    if not opened:
        return f"The browser did not confirm that it opened {label}."
    return f"Browser opening requested for {label} ({url}). Page load not verified."


def open_website(name: str) -> str:
    key = name.strip().lower()
    url = WEBSITES.get(key)
    if url is None:
        return f"'{name}' is not an approved website. Approved: {', '.join(sorted(WEBSITES))}."
    return _open(url, key)


def search_web(query: str) -> str:
    query = query.strip()
    if not 0 < len(query) <= 200:
        return "A search query must be 1 to 200 characters."
    # Host is fixed; the query is URL-encoded, so it can't change where we go.
    return _open(f"https://www.google.com/search?q={quote_plus(query)}", f"a search for '{query}'")
