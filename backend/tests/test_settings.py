import pytest

from backend.settings import Environment, load_settings


def test_local_is_the_default():
    settings = load_settings({})
    assert settings.environment is Environment.LOCAL
    assert settings.log_level == "DEBUG"
    assert settings.database_path == "undercover.local.db"


def test_environments_differ():
    development = load_settings({"APP_ENV": "development"})
    production = load_settings({"APP_ENV": "production"})
    assert development.log_level == "INFO"
    assert production.log_level == "WARNING"
    assert development.database_path != production.database_path


def test_overrides():
    settings = load_settings(
        {"DATABASE_PATH": ":memory:", "BACKEND_URL": "http://api", "LOG_LEVEL": "ERROR"}
    )
    assert settings.database_path == ":memory:"
    assert settings.backend_url == "http://api"
    assert settings.log_level == "ERROR"


def test_unknown_environment_is_rejected():
    with pytest.raises(ValueError, match="staging"):
        load_settings({"APP_ENV": "staging"})


def test_reads_the_process_environment(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    assert load_settings().environment is Environment.PRODUCTION
