"""Answers for requests that cannot be carried out: a page that says what to do next.

Programs, and visitors who still have to sign in, get a short plain answer instead. They never see
the frame of Flipper's own pages.
"""

from __future__ import annotations

import os
import sqlite3

from fastapi import FastAPI, Request
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException

from web import security
from web.context import render, storage

_FOR_PROGRAMS = ("/api/", "/static/")
_RECORDS = ("/inventory", "/sales", "/deals")

_MISSING_RECORD = ("Record not found", "The requested local record does not exist.")
_OTHERWISE = ("Request error", "The request could not be completed.")
_WORDS = {
    404: (
        "Page not found",
        "There is nothing at this address. What was here may have been removed since.",
    ),
    405: (
        "Nothing to show here",
        "This address only receives forms. Go back to the page with the form, or start again "
        "from the menu.",
    ),
    413: (
        "This form is too long",
        "Nothing was saved, because this form is too long. Go back, shorten the longest text, "
        "and send it again.",
    ),
    422: (
        "Address not understood",
        "Flipper does not understand a part of this address. Open the page again from the menu.",
    ),
    500: (
        "Something went wrong",
        "Flipper met an error that it did not expect. Check whether your last change was saved "
        "before you repeat it. The window in which Flipper runs shows the details.",
    ),
}
_NO_DATABASE = (
    "Database unavailable",
    "Flipper could not read the local inventory database. Check the path and try again.",
)


def _gets_a_page(request: Request) -> bool:
    signed_in = getattr(request.state, "signed_in", False)
    may_look = signed_in or not getattr(request.state, "auth_enabled", True)
    return may_look and not request.url.path.startswith(_FOR_PROGRAMS)


def _page(request: Request, status_code: int, words: tuple[str, str]) -> Response:
    title, message = words
    return render(
        request, "error.html", section="", title=title, message=message, status_code=status_code
    )


async def _http_error(request: Request, exc: HTTPException) -> Response:
    if not _gets_a_page(request):
        return await http_exception_handler(request, exc)
    words = _WORDS.get(exc.status_code, _OTHERWISE)
    if exc.status_code == 404 and request.url.path.startswith(_RECORDS):
        words = _MISSING_RECORD
    page = _page(request, exc.status_code, words)
    page.headers.update(exc.headers or {})
    return page


async def _unreadable_address(request: Request, exc: RequestValidationError) -> Response:
    if not _gets_a_page(request):
        return await request_validation_exception_handler(request, exc)
    if any(error["loc"][0] == "path" for error in exc.errors()):
        return _page(request, 404, _MISSING_RECORD)
    return _page(request, 422, _WORDS[422])


def _database_words(error: Exception, *, is_form: bool) -> tuple[str, str]:
    # The lowest byte is the kind of an error. The others say more about it.
    kind = getattr(error, "sqlite_errorcode", 0) & 0xFF
    if kind not in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_BUSY):
        return _NO_DATABASE
    database = os.path.abspath(storage().inventory_database)
    if kind == sqlite3.SQLITE_READONLY:
        return (
            "Nothing was saved",
            f"The file with your records is write-protected: {database}. Allow changes to it, then "
            "go back and send the form again.",
        )
    in_use = f"Another program is using the file with your records: {database}."
    if is_form:
        return "Nothing was saved", f"{in_use} Go back and send the form again."
    return "Your records are in use", f"{in_use} Open the page again in a moment."


async def _database_error(request: Request, exc: Exception) -> Response:
    if not _gets_a_page(request):
        return JSONResponse({"detail": "Database unavailable"}, status_code=503)
    return _page(request, 503, _database_words(exc, is_form=request.method == "POST"))


async def _unexpected_error(request: Request, _exc: Exception) -> Response:
    """The error itself goes to the server's log, never to the page."""
    if _gets_a_page(request):
        response = _page(request, 500, _WORDS[500])
    else:
        response = JSONResponse({"detail": "Internal Server Error"}, status_code=500)
    # This answer is made outside of the middleware that gives all others their headers.
    path = request.url.path
    access = security.classify(request.method.upper(), path)
    security.apply_security_headers(response, security.current_config(), access, path)
    return response


def register(app: FastAPI) -> None:
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _unreadable_address)
    app.add_exception_handler(sqlite3.Error, _database_error)
    app.add_exception_handler(RuntimeError, _database_error)
    app.add_exception_handler(Exception, _unexpected_error)
