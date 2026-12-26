FROM ghcr.io/astral-sh/uv:0.9-python3.12-bookworm-slim AS build
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev
# About 40 MB. A copy in the project folder is used if it is there.
COPY scripts/get_models.py models* models/
RUN python models/get_models.py models && rm models/get_models.py

FROM python:3.12-slim-bookworm
WORKDIR /srv
RUN useradd --system --uid 10001 app
COPY --from=build /srv/.venv /srv/.venv
COPY . .
COPY --from=build /srv/models /srv/models
ENV PATH=/srv/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN mkdir var && chown app var
USER app
EXPOSE 8000
# WEB_CONCURRENCY sets the number of processes. Connections stay open longer than those of a load
# balancer (often 60 s); otherwise it sometimes picks one that is just closing, and answers 502.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-keep-alive", "75"]
