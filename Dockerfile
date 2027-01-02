FROM python:3.10-slim AS build-tools

COPY --from=ghcr.io/astral-sh/uv:0.7.14 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

FROM build-tools AS lock-export
WORKDIR /build
COPY pyproject.toml poetry.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv tool run --isolated --from poetry==2.1.4 --with poetry-plugin-export==1.9.0 \
      poetry export --only main --format requirements.txt --output requirements.txt

FROM build-tools AS dependencies
COPY --from=lock-export /build/requirements.txt /tmp/requirements.txt
# Keep the numerical libraries and drop their upstream tests and Plotly's notebook extension.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv /opt/venv \
    && uv pip sync --python /opt/venv/bin/python --require-hashes /tmp/requirements.txt \
    && site_packages="$(/opt/venv/bin/python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" \
    && find "$site_packages/numpy" "$site_packages/pandas" "$site_packages/scipy" "$site_packages/pyarrow" \
       -type d -name tests -prune -exec rm -rf {} + \
    && rm -rf /opt/venv/share/jupyter "$site_packages/jupyterlab_plotly"

FROM python:3.10-slim

RUN groupadd --system --gid 10001 pfn \
    && useradd --system --uid 10001 --gid pfn --create-home pfn

WORKDIR /app
COPY --link --from=dependencies /opt/venv /opt/venv
COPY src/ ./src/
COPY images/ ./images/
COPY .streamlit/config.toml ./.streamlit/config.toml

ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER pfn
EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8501/_stcore/health', timeout=2).close()"]

ENTRYPOINT ["streamlit", "run", "src/0_🏠_Home.py", "--server.port=8501", "--server.address=0.0.0.0"]
