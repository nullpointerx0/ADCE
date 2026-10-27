FROM python:3.12.7-slim

WORKDIR /srv
COPY pyproject.toml ./
COPY src/ src/
RUN pip install --no-cache-dir .

EXPOSE 8000
CMD ["uvicorn", "adce.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
