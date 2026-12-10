import os
import subprocess
import sys
from pathlib import Path

import pytest

from security_config import (
    PLACEHOLDER_SECRETS,
    insecure_production_settings,
    validate_production_settings,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent
STRONG_SECRET = "x" * 48


@pytest.fixture
def production_env(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", STRONG_SECRET)
    monkeypatch.setenv("PD_ENCRYPTION_KEY", STRONG_SECRET + "pd")
    return monkeypatch


def test_production_with_strong_keys_starts(production_env):
    validate_production_settings()
    assert insecure_production_settings() == []


@pytest.mark.parametrize("name", ["SECRET_KEY", "PD_ENCRYPTION_KEY"])
@pytest.mark.parametrize("value", sorted(PLACEHOLDER_SECRETS) + ["", "   "])
def test_production_refuses_placeholder_or_empty_keys(production_env, name, value):
    production_env.setenv(name, value)
    with pytest.raises(RuntimeError, match=name):
        validate_production_settings()


def test_production_refuses_missing_keys(production_env):
    production_env.delenv("SECRET_KEY")
    production_env.delenv("PD_ENCRYPTION_KEY")
    with pytest.raises(RuntimeError) as exc_info:
        validate_production_settings()
    assert "SECRET_KEY" in str(exc_info.value)
    assert "PD_ENCRYPTION_KEY" in str(exc_info.value)


def test_development_keeps_working_with_placeholders(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SECRET_KEY", "change-this-secret-in-dev")
    monkeypatch.setenv("PD_ENCRYPTION_KEY", "change-this-key-in-dev")
    validate_production_settings()


def test_dev_test_users_never_enabled_in_production(production_env):
    from dev_seed import dev_test_users_enabled

    production_env.setenv("ENABLE_DEV_TEST_USERS", "true")
    assert dev_test_users_enabled() is False


def test_dev_test_users_still_enabled_in_development(monkeypatch):
    from dev_seed import dev_test_users_enabled

    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("ENABLE_DEV_TEST_USERS", "true")
    assert dev_test_users_enabled() is True


def test_app_does_not_start_in_production_with_default_key():
    """Настоящий запуск: импорт main.py должен упасть с понятной ошибкой."""
    env = {
        **os.environ,
        "APP_ENV": "production",
        "SECRET_KEY": "change-this-secret-in-dev",
        "PD_ENCRYPTION_KEY": STRONG_SECRET,
    }
    result = subprocess.run(
        [sys.executable, "-c", "import main"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode != 0
    assert "APP_ENV=production" in result.stderr
    assert "SECRET_KEY" in result.stderr
