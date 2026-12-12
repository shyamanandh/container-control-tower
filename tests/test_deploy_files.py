"""The deployment files: pinned versions, a complete .env.example, safe Docker ports, CI rules."""

import re
from pathlib import Path

import pytest
import yaml

from tests.conftest import skip_or_fail_without_db

ROOT = Path(__file__).resolve().parents[1]


def read(name: str) -> str:
    return (ROOT / name).read_text("utf-8")


def test_every_requirement_is_pinned_to_one_version():
    for name in ("requirements.txt", "requirements-dev.txt"):
        for line in read(name).splitlines():
            line = line.split("#")[0].strip()
            if line and not line.startswith("-r"):
                assert re.search(r"==\d", line), f"{name}: {line} is not pinned"


def test_no_pytorch_in_the_requirements_and_the_image_build_checks_for_it():
    reqs = read("requirements.txt").lower()
    assert "torch" not in reqs.replace("no pytorch", "")
    assert "sentence_transformers" not in reqs
    docker = read("Dockerfile")
    assert "exit 1" in docker and "torch" in docker  # the build fails if torch gets in


def test_env_example_lists_every_setting_the_code_reads():
    example = read(".env.example")
    for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "POSTGRES_HOST",
                "POSTGRES_PORT", "GEMINI_API_KEY", "GEMINI_MODEL",
                "GEMINI_MIN_SECONDS_BETWEEN_CALLS", "CCT_API_URL", "CCT_REQUIRE_DB"):
        assert re.search(rf"^#?\s*{key}=", example, re.M), key
    assert not re.search(r"AIza|sk-[A-Za-z0-9]{20}", example)


def test_secrets_never_enter_an_image_or_git():
    ignore = read(".dockerignore").splitlines()
    assert ".env" in ignore
    assert ".env" in read(".gitignore").splitlines()
    assert "COPY .env" not in read("Dockerfile") and "ENV GEMINI" not in read("Dockerfile")


def test_every_published_port_is_on_localhost_only():
    compose = yaml.safe_load(read("docker-compose.yml"))
    for name, service in compose["services"].items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name}: {port}"


def test_bootstrap_runs_before_the_api_and_the_ui_gets_no_env_file():
    services = yaml.safe_load(read("docker-compose.yml"))["services"]
    api_waits = services["api"]["depends_on"]["bootstrap"]["condition"]
    assert api_waits == "service_completed_successfully"
    assert services["bootstrap"]["depends_on"]["db"]["condition"] == "service_healthy"
    assert "env_file" not in services["ui"]
    assert services["ui"]["environment"]["CCT_API_URL"] == "http://api:8000"


def test_ci_has_postgres_requires_the_database_and_never_calls_gemini():
    ci = yaml.safe_load(read(".github/workflows/ci.yml"))
    job = ci["jobs"]["test"]
    assert job["services"]["postgres"]["image"] == "postgres:16"
    assert job["env"]["CCT_REQUIRE_DB"] == "1"
    assert job["env"]["GEMINI_API_KEY"] == ""
    text = read(".github/workflows/ci.yml")
    assert "ruff check" in text and "pytest" in text
    assert "eval_agent" not in text and "${{ secrets" not in text


def test_without_a_database_ci_fails_and_a_local_run_skips(monkeypatch):
    monkeypatch.setenv("CCT_REQUIRE_DB", "1")
    with pytest.raises(pytest.fail.Exception):
        skip_or_fail_without_db()
    monkeypatch.delenv("CCT_REQUIRE_DB")
    with pytest.raises(pytest.skip.Exception):
        skip_or_fail_without_db()


def test_the_license_is_mit():
    assert read("LICENSE").startswith("MIT License")
