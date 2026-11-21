"""One answer for a stray integrity error reaching the API (F2, FEATURES_V2.md).

The API does not expose governed tables, so most integrity failures never get here. Any that does, from
a unique, foreign-key or check violation, or an already-normalised ``ConstraintRefused``, becomes the same
409 with the same body: no constraint name, key, table or detail.
"""

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from adce.db.errors import MESSAGE, SQLSTATE, ConstraintRefused

BODY = {"error": "CONSTRAINT_REFUSED", "detail": MESSAGE, "sqlstate": SQLSTATE}


def install(app: FastAPI) -> None:
    async def refused(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(BODY, status_code=409)

    app.add_exception_handler(psycopg.errors.IntegrityError, refused)
    app.add_exception_handler(ConstraintRefused, refused)
