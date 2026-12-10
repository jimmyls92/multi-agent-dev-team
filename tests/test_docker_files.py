"""Tests that the Docker files meet the rubric (C4.6, C4.8, DEC-282, DEC-283, DEC-287).

They read the files only; the clean ``docker compose up`` is checked by hand
(AC-4.4-25, AC-4.4-26) and kept in ``docs/evidence/c4_8/``.
"""

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
RECORDS = ["docs/cost_reports", "docs/run_logs", "workspace_coder", "workspace_coder_history",
           "workspace_qa", ".llm_cache"]
"""Folders a run writes: mounted from the host, prepared by the entrypoint, never in the image."""


def _instructions(dockerfile: Path) -> list[tuple[str, str]]:
    """Returns a Dockerfile's instructions as (keyword, arguments), continuations joined.

    Args:
        dockerfile: The file.

    Returns:
        One pair per instruction, the keyword in upper case.
    """
    text = dockerfile.read_text(encoding="utf-8").replace("\\\n", " ")
    lines = [line.strip() for line in text.splitlines()]
    return [(line.split(None, 1)[0].upper(), line.split(None, 1)[1] if " " in line else "")
            for line in lines if line and not line.startswith("#")]


def test_ac_4_4_23_dockerfile():
    steps = _instructions(ROOT / "Dockerfile")
    keywords = [k for k, _ in steps]

    assert steps[0] == ("FROM", "python:3.11-slim")
    assert any(k == "RUN" and "pip install" in a and "-r requirements.txt" in a for k, a in steps)
    entrypoint = json.loads(next(a for k, a in steps if k == "ENTRYPOINT"))
    assert entrypoint[:3] == ["/app/docker-entrypoint.sh", "python", "main.py"]
    assert keywords.count("ENTRYPOINT") == 1 and "CMD" in keywords
    assert any(k == "ARG" and a.startswith("UID=") for k, a in steps)
    assert any(k == "RUN" and "DefaultEmbeddingFunction" in a for k, a in steps)

    script = (ROOT / "docker-entrypoint.sh").read_text(encoding="utf-8")
    assert script.startswith("#!/bin/sh\n") and "\r" not in script
    # DEC-287: the agent and the generated code never run as root.
    assert 'exec setpriv --reuid=app --regid=app --init-groups "$@"' in script
    # setpriv keeps root's HOME; the embedding model is cached under app's.
    assert "export HOME=/home/app" in script
    # DEC-291: a folder the host user already owns keeps its owner.
    assert 'if [ "$(stat -c %u "/app/$folder")" = "0" ]; then' in script
    for folder in RECORDS:
        assert folder in script, folder

    ignored = {line.strip().rstrip("/") for line in
               (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()}
    for entry in [".env*", "!.env.example", ".llm_cache", ".chroma", ".venv", ".git", *RECORDS]:
        assert entry in ignored, entry


def test_ac_4_4_24_compose():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    chroma, agent = services["chroma"], services["agent"]

    assert chroma["image"] == "chromadb/chroma:1.5.9"
    assert "/api/v2/heartbeat" in " ".join(chroma["healthcheck"]["test"])
    assert agent["depends_on"] == {"chroma": {"condition": "service_healthy"}}
    assert agent["env_file"] == [".env"] or agent["env_file"] == ".env"
    assert agent["environment"]["CHROMA_HOST"] == "chroma"
    assert agent["healthcheck"]["test"]
    mounts = {volume.split(":")[0].removeprefix("./"): volume.split(":")[1] for volume in agent["volumes"]}
    for folder in RECORDS:
        assert mounts.get(folder) == f"/app/{folder}", folder
    assert "OPENROUTER_API_KEY" not in json.dumps(compose)
