FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements.txt -r requirements-dev.txt
# Run as the host user's uid so the 0600 secrets files mounted from the host are readable only by this app.
ARG APP_UID=1000
RUN useradd -u ${APP_UID} -m app && mkdir -p /data && chown app /data
USER app
# Official Claude Code CLI (subscription mode: `claude -p` authenticated by CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`).
# Installed before the app code so code changes don't re-download it.
RUN curl -fsSL https://claude.ai/install.sh | bash && /home/app/.local/bin/claude --version
ENV PATH=/home/app/.local/bin:$PATH DISABLE_AUTOUPDATER=1
COPY app ./app
COPY tests ./tests
COPY pytest.ini ./
EXPOSE 8088
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8088", "--proxy-headers"]
