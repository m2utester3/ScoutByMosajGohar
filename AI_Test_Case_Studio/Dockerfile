# Scout - production container image.
#
# Build:  docker build -t scout:latest .
# Run:    docker run -p 8501:8501 --env-file .env scout:latest
#
# Notes:
# - slim (not alpine): Playwright's Chromium and its shared-library dependencies are built and
#   tested against glibc, not musl - alpine saves image size but breaks `playwright install
#   --with-deps` in ways that are painful to debug. Debian slim is the supported path.
# - DATABASE_URL is read by db_backend.py at import time (see auth.py) - set it as a secret at
#   deploy time (App Runner / ECS) to point Scout at RDS Postgres. Leave it unset only for a
#   quick local smoke test, in which case Scout falls back to an in-container SQLite file that
#   is LOST on every restart - fine for a five-minute check, not for anything you want to keep.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

WORKDIR /app

# System packages: build tools for any pip package that needs to compile, plus curl for the
# container healthcheck. Playwright's own OS-level dependencies (libnss3, libatk, fonts, etc.)
# are installed separately below via `playwright install --with-deps`, not listed by hand here.
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

# Chromium + its OS-level shared libraries for Automation Testing's Web Application tab.
# --with-deps runs the equivalent of `playwright install-deps` for you inside the image.
RUN playwright install chromium --with-deps

COPY . .

# Redirect Scout's local-disk config/state dir (~/.scout - see auth.py's DATA_DIR) to a path
# under /app rather than the container user's real home, purely so it's obvious and inspectable;
# it is still container-local, ephemeral storage either way. The DATABASE_URL secret (RDS) is
# what actually makes user/audit/entitlement data durable across restarts - see DEPLOY_AWS.md.
ENV HOME=/app

EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -f http://localhost:8501/_stcore/health || exit 1

ENTRYPOINT ["streamlit", "run", "app.py", \
            "--server.port=8501", \
            "--server.address=0.0.0.0", \
            "--server.headless=true", \
            "--server.enableCORS=false", \
            "--server.enableXsrfProtection=true"]
