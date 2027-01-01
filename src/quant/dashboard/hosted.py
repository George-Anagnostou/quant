"""Single-owner deployment boundary for the dashboard and all mounted APIs."""

import base64
import hmac
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse

from quant.dashboard import server
from quant.database import initialize_database
from quant.ingestion import IngestionWorker


def configuration():
    origin = os.environ["QUANT_ORIGIN"]
    public = urlsplit(origin)
    if (
        public.scheme != "https"
        or not public.hostname
        or public.username is not None
        or origin != f"https://{public.netloc}"
    ):
        raise ValueError("QUANT_ORIGIN requires a canonical https://host[:port]")
    directory = Path(os.environ["CREDENTIALS_DIRECTORY"])
    password, token = [
        (directory / name).read_text().strip() for name in ("web-password", "api-token")
    ]
    if password == token or not all(
        re.fullmatch(r"[-_A-Za-z0-9]{32,128}", s) for s in (password, token)
    ):
        raise ValueError("Supply distinct random web and API credentials")
    basic = base64.b64encode(f"quant:{password}".encode())
    return (
        origin,
        os.environ["QUANT_LOCAL_HOST"],
        b"Basic " + basic,
        f"Bearer {token}".encode(),
    )


@asynccontextmanager
async def lifespan(app):
    logging.basicConfig(level=logging.INFO)
    app.state.auth = configuration()
    path = Path(os.environ["QUANT_DATABASE"])
    initialize_database(path)
    worker = IngestionWorker(
        path, backup=False, benchmarks=("SPY", "QQQ", "DIA", "IWM")
    )
    server.configure(path, worker)
    worker.start()
    try:
        yield
    finally:
        worker.stop()


app = FastAPI(lifespan=lifespan, openapi_url=None)


@app.middleware("http")
async def private(request: Request, call_next):
    origin, local, basic, bearer = request.app.state.auth
    public = urlsplit(origin).netloc
    headers = request.headers
    origins = headers.getlist("origin")
    if (
        len(headers.getlist("host")) != 1
        or headers["host"] not in {local, public}
        or "tailscale-funnel-request" in headers
        or (origins and origins != [origin])
    ):
        return PlainTextResponse("Forbidden", 403)
    clients = os.getenv("QUANT_PROXY_CLIENTS")
    if clients and (headers["host"] == public or "x-forwarded-for" in headers):
        if len(headers.getlist("x-forwarded-for")) != 1 or headers[
            "x-forwarded-for"
        ] not in clients.split(","):
            return PlainTextResponse("Forbidden", 403)
    values = headers.getlist("authorization")
    value = values[0].encode() if len(values) == 1 else b""
    api = hmac.compare_digest(value, bearer)
    if not api and not hmac.compare_digest(value, basic):
        return PlainTextResponse(
            "Authentication required",
            401,
            headers={
                "WWW-Authenticate": 'Basic realm="Quant"',
                "Cache-Control": "no-store",
            },
        )
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        if not api and origins != [origin]:
            return PlainTextResponse("Same-origin browser request required", 403)
        request.state.owner_write = True
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    return response


app.mount("/", server.app)
