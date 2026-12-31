FROM python:3.12.7-slim AS api

WORKDIR /srv

# Dependencies and the build backend first, read from pyproject.toml alone,
# so that a change under src/ reuses this layer instead of reinstalling them.
COPY pyproject.toml ./
RUN python -c "import tomllib; p = tomllib.load(open('pyproject.toml', 'rb')); print('\n'.join(p['build-system']['requires'] + p['project']['dependencies']))" > /tmp/requirements.txt \
 && pip install --no-cache-dir -r /tmp/requirements.txt

# No network from here, enforced by --no-index: the backend is already
# installed, so the source layer needs no isolated build environment.
COPY src/ src/
RUN pip install --no-cache-dir --no-index --no-deps --no-build-isolation .

EXPOSE 8000
CMD ["uvicorn", "adce.api.main:app", "--host", "0.0.0.0", "--port", "8000"]

# The demonstration image: the same dependencies and package, plus what the page server, the live panels and the one-shot
# initialisation read from the repository (migrations, demo scripts, recorded evidence, the docs/STATUS.md it serves as /status).
# It is built from the api stage, so the two share every layer below this line. Nothing here holds a key or a password.
FROM api AS demo
# httpx is what the seed's in-process ingestion (FastAPI's TestClient) needs; pinned in docker/demo-requirements.txt.
COPY docker/demo-requirements.txt /tmp/demo-requirements.txt
RUN pip install --no-cache-dir -r /tmp/demo-requirements.txt
COPY migrations/ migrations/
COPY demo/ demo/
COPY tests/__init__.py tests/helpers.py tests/
COPY tests/vectors/ tests/vectors/
COPY bench/evidence/ bench/evidence/
COPY docs/STATUS.md docs/STATUS.md
CMD ["python", "demo/ui/server.py"]

# Last stage, so that `docker build -f docker/Dockerfile .` without a target still produces the api image.
FROM api AS api-default
