FROM python:3.12.7-slim

WORKDIR /srv

# Dependencies and the build backend first, read from pyproject.toml alone,
# so that a change under src/ reuses this layer instead of reinstalling them.
COPY pyproject.toml ./
RUN python -c "import tomllib; p = tomllib.load(open('pyproject.toml', 'rb')); print('\n'.join(p['build-system']['requires'] + p['project']['dependencies']))" > /tmp/requirements.txt \
 && pip install --no-cache-dir -r /tmp/requirements.txt

# No network from here: the backend is already installed, so the source
# layer builds without fetching an isolated build environment.
COPY src/ src/
RUN pip install --no-cache-dir --no-deps --no-build-isolation .

EXPOSE 8000
CMD ["uvicorn", "adce.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
