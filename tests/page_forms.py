"""Read the forms of a page: what a browser would send, and what the owner can see."""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from web.context import notices


def said(answer) -> str:
    """What the page that a form leads to has to say. Its address does not tell."""
    (token,) = parse_qs(urlsplit(answer.headers["location"]).query)["notice"]
    return " ".join(notices.read(token).values())


class _Forms(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[tuple[str, dict[str, str]]] = []
        self._fields: dict[str, str] | None = None
        self._select: str | None = None
        self._area: str | None = None

    def handle_starttag(self, tag, attrs):
        given = dict(attrs)
        name = given.get("name")
        if tag == "form":
            self._fields = {}
            if (given.get("method") or "get").lower() == "post":
                self.forms.append(((given.get("action") or "").partition("#")[0], self._fields))
        elif self._fields is None:
            return
        elif tag == "input" and name:
            ticked = given.get("type") not in ("checkbox", "radio") or "checked" in given
            if ticked:
                self._fields[name] = given.get("value") or ""
        elif tag == "select" and name:
            self._select = name
        elif tag == "option" and self._select is not None:
            # A list without a chosen option sends its first one.
            if "selected" in given or self._select not in self._fields:
                self._fields[self._select] = given.get("value") or ""
        elif tag == "textarea" and name:
            self._area = name
            self._fields[name] = ""

    def handle_data(self, data):
        if self._area is not None and self._fields is not None:
            self._fields[self._area] += data

    def handle_endtag(self, tag):
        if tag == "form":
            self._fields = None
        elif tag == "select":
            self._select = None
        elif tag == "textarea" and self._area is not None and self._fields is not None:
            # Browsers read CR LF as one line end, drop one right after the tag, and send CR LF.
            text = self._fields[self._area].replace("\r\n", "\n").removeprefix("\n")
            self._fields[self._area] = text.replace("\n", "\r\n")
            self._area = None


def read_form(page, action: str) -> dict[str, str]:
    """The fields of the form that is sent to this address, filled in as they are on the page."""
    reader = _Forms()
    reader.feed(page.text)
    found = [fields for address, fields in reader.forms if address == action]
    assert len(found) == 1, (action, [address for address, _ in reader.forms])
    return found[0]


class _Folded(HTMLParser):
    def __init__(self, css_class: str) -> None:
        super().__init__()
        self.found: list[str] = []
        self._class = css_class
        self._open: list[bool] = []

    def handle_starttag(self, tag, attrs):
        given = dict(attrs)
        if given.get("class") == self._class and not all(self._open):
            self.found.append(given.get("id") or tag)
        if tag == "details":
            self._open.append("open" in given)

    def handle_endtag(self, tag):
        if tag == "details":
            self._open.pop()


def folded_away(page, css_class: str) -> list[str]:
    """The elements of this class that nobody sees before opening the section around them."""
    reader = _Folded(css_class)
    reader.feed(page.text)
    return reader.found
