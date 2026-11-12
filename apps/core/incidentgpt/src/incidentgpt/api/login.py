"""The console's login gate and its sign-in / sign-out routes.

`install(app)` is the one thing app.py calls. It mounts /login and
/logout and adds a gate in front of everything else.

What stays open to THIS gate, and why: the Watcher, the Alertmanager
webhook receiver and the evaluation harness all post to /internal/*, and
Kubernetes probes /health -- none of them can do a browser login, and
gating them would stop incident detection. "Open to the session gate" is
not "open": /internal/* authenticates with a shared bearer token
(api/internal_auth.py, fails closed) and /api/v1 with scoped service
tokens (api/service_auth.py). Everything else, including the
approve/reject/verify forms that execute real cluster actions and the API
explorer, requires a session -- and the gate hands the signed-in account to
the routes behind it (auth.current_operator()) for the audit trail.
"""
from __future__ import annotations

import asyncio
from urllib.parse import quote

from fastapi import APIRouter, FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from incidentgpt.api import auth, theme

SESSION_COOKIE = "igpt_session"

router = APIRouter()


def is_open(path: str) -> bool:
    """Routes reachable without a browser session.

    /api/v1 is on this list because it is not a browser surface: its
    caller is the frontend's server, which authenticates with a scoped
    service token (api/service_auth.py, enforced by the router itself),
    not a cookie. Being open to the *session gate* does not make it open.
    """
    return path in ("/health", "/login", "/logout") or path.startswith(("/internal/", "/api/v1/"))


def _login_url(request: Request) -> str:
    # Only a GET page is worth coming back to; a POST-only URL (a form
    # action) would just 405 after login.
    if request.method != "GET":
        return "/login"
    target = request.url.path
    if request.url.query:
        target += "?" + request.url.query
    return f"/login?next={quote(target, safe='')}"


async def gate(request: Request, call_next):
    if is_open(request.url.path):
        return await call_next(request)
    operator = auth.verify_session(request.cookies.get(SESSION_COOKIE))
    if operator is None:
        return RedirectResponse(_login_url(request), status_code=303)
    # The routes behind the gate learn who is signed in from here (the audit trail records it).
    token = auth.bind_operator(operator)
    try:
        return await call_next(request)
    finally:
        auth.unbind_operator(token)


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next_path: str = Query("/", alias="next")) -> Response:
    target = auth.safe_next(next_path)
    if auth.verify_session(request.cookies.get(SESSION_COOKIE)) is not None:
        return RedirectResponse(target, status_code=303)
    return HTMLResponse(theme.login_document(next_path=target, configured=auth.configured()))


@router.post("/login")
async def sign_in(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next_path: str = Form("/", alias="next"),
) -> Response:
    target = auth.safe_next(next_path)
    if not auth.configured():
        return HTMLResponse(
            theme.login_document(next_path=target, configured=False), status_code=503
        )
    if not auth.check_credentials(username, password):
        # One message for every kind of failure, after a pause, so neither
        # the answer nor its timing says which field was wrong.
        await asyncio.sleep(auth.FAILURE_DELAY_SECONDS)
        return HTMLResponse(
            theme.login_document(
                next_path=target, error="Credentials not recognised.", username=username
            ),
            status_code=401,
        )
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        auth.issue_session(username),
        max_age=auth.SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )
    return response


@router.post("/logout")
def sign_out() -> Response:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


def install(app: FastAPI) -> None:
    app.include_router(router)
    app.middleware("http")(gate)
