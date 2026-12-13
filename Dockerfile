FROM python:3.10-slim AS dependencies

COPY --from=ghcr.io/astral-sh/uv:0.7.14 /uv /usr/local/bin/uv
ENV UV_NO_CACHE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

WORKDIR /build
COPY pyproject.toml poetry.lock ./
RUN uv tool run --isolated --from poetry==2.1.4 --with poetry-plugin-export==1.9.0 \
      poetry export --only main --format requirements.txt --output requirements.txt \
    && uv venv /opt/venv \
    && uv pip sync --python /opt/venv/bin/python --require-hashes requirements.txt

FROM python:3.10-slim

RUN groupadd --system --gid 10001 pfn \
    && useradd --system --uid 10001 --gid pfn --create-home pfn

WORKDIR /app
COPY --from=dependencies /opt/venv /opt/venv
COPY src/ ./src/
COPY images/ ./images/
COPY .streamlit/config.toml ./.streamlit/config.toml

ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER pfn
EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8501/_stcore/health', timeout=2).close()"]

ENTRYPOINT ["streamlit", "run", "src/0_🏠_Home.py", "--server.port=8501", "--server.address=0.0.0.0"]
