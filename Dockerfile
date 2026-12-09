# The agent image (C4.8, DEC-282): Python 3.11, the pinned dependencies, the
# embedding model baked in, and an entrypoint that runs the team as a
# non-root user (DEC-276, DEC-287). Secrets come only from env_file at run time.
FROM python:3.11-slim

# UID of the user the agent runs as; match the host user so the records the
# run writes on the mounted folders belong to it.
ARG UID=1000

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN useradd --create-home --uid "${UID}" app

WORKDIR /app

COPY requirements.txt constraints.txt ./
RUN pip install -r requirements.txt

# Chroma's default embedding model, downloaded once at build time into the
# user's home, so a clean start needs no download but the model calls.
USER app
RUN python -c "from chromadb.utils.embedding_functions import DefaultEmbeddingFunction; DefaultEmbeddingFunction()(['warm up'])"
USER root

COPY . .
RUN sed -i 's/\r$//' docker-entrypoint.sh && chmod 755 docker-entrypoint.sh

# DEC-287: starts as root only to prepare the mounted folders, then runs the
# command as the app user.
ENTRYPOINT ["/app/docker-entrypoint.sh", "python", "main.py"]
CMD ["Build a Python module that implements a binary search tree with insert, search, and in-order traversal methods, with full test coverage."]
