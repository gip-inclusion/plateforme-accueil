FROM python:3.15-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-cache --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-cache --no-dev
RUN .venv/bin/python manage.py collectstatic --noinput

EXPOSE 8080
# Threads, so that a blog import (up to 20 s, see `accueil/blog.py`) does not
# hold up the visitors served by the same, single worker.
CMD [".venv/bin/gunicorn", "config.wsgi", "--bind", "0.0.0.0:8080", "--threads", "4"]
