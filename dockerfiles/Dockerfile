# define an alias for the specific python version used in this file.
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim AS python

ARG BUILD_ENVIRONMENT=production
ARG APP_HOME=/app

# Python build stage
FROM python AS python-build-stage

WORKDIR ${APP_HOME}

# we need to move the virtualenv outside of the $APP_HOME directory because it will be overriden by the docker compose mount
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0

# Install apt packages
RUN apt-get update && apt-get install --no-install-recommends -y \
  # dependencies for building Python packages
  build-essential \
  # psycopg dependencies
  libpq-dev

# Requirements are installed here to ensure they will be cached.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock:rw \
    uv sync --no-install-project --group=${BUILD_ENVIRONMENT}

COPY . ${APP_HOME}

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock:rw \
    uv sync --group=${BUILD_ENVIRONMENT}

# Python 'run' stage
FROM python AS python-run-stage

ENV BUILD_ENV=${BUILD_ENVIRONMENT}
ENV DJANGO_SETTINGS_MODULE=wbozon.settings.${BUILD_ENVIRONMENT}

WORKDIR ${APP_HOME}

# devcontainer dependencies and utils
RUN apt-get update && apt-get install --no-install-recommends -y \
  sudo git bash-completion nano ssh curl

# Create devcontainer user and add it to sudoers
RUN groupadd --gid 1000 developer \
  && useradd --uid 1000 --gid developer --shell /bin/bash --create-home developer \
  && echo developer ALL=\(root\) NOPASSWD:ALL > /etc/sudoers.d/developer \
  && chmod 0440 /etc/sudoers.d/developer

# Install required system dependencies
RUN apt-get update && apt-get install --no-install-recommends -y \
  # psycopg dependencies
  libpq-dev \
  # translations dependencies
  gettext \
  # cleaning up unused files
  && apt-get purge -y --auto-remove -o APT::AutoRemove::RecommendsImportant=false \
  && rm -rf /var/lib/apt/lists/*

COPY ./dockerfiles/entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//g' /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Copy the application from the builder
COPY --from=python-build-stage ${APP_HOME} ${APP_HOME}

# Place executables in the environment at the front of the path
ENV PATH="${APP_HOME}/.venv/bin:$PATH"

ENTRYPOINT ["/entrypoint.sh"]
