# reportgen in a container. The official Playwright image already holds Chromium and the
# system libraries it needs; its tag must match the playwright version in uv.lock (1.65.2).
#
#   docker build -t reportgen .
#   docker run --rm --init --ipc=host -v "$PWD:/work" reportgen render cve-report data.json -o report.pdf
#
# Chromium's OS sandbox inside Docker needs Playwright's seccomp profile
# (https://playwright.dev/python/docs/docker). Without it reportgen warns and runs with
# the other protections; add --require-sandbox to refuse instead.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    TZ=UTC \
    LANG=C.UTF-8

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev

USER pwuser
WORKDIR /work
ENTRYPOINT ["/app/.venv/bin/reportgen"]
CMD ["--help"]
