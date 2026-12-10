"""Проверка настроек безопасности при запуске.

APP_ENV=production включает «боевой режим»: в нём сервер не стартует,
если секретные ключи не заданы или оставлены значениями-заглушками.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

PRODUCTION_ENV_NAMES = frozenset({"production", "prod"})

# Значения-заглушки из docker-compose.yml, .env.example и кода.
# Любой, кто видел репозиторий, знает их, поэтому в продакшене они запрещены.
PLACEHOLDER_SECRETS = frozenset(
    {
        "change-me",
        "change-this-secret-in-dev",
        "change-this-secret-in-production",
        "change-this-key-in-dev",
        "dev-tpmpk-key-change-me",
    }
)

REQUIRED_PRODUCTION_SECRETS = ("SECRET_KEY", "PD_ENCRYPTION_KEY")


def is_production() -> bool:
    return os.getenv("APP_ENV", "").strip().lower() in PRODUCTION_ENV_NAMES


def insecure_production_settings() -> list[str]:
    """Имена переменных, которые в продакшене пустые или равны заглушке."""
    problems = []
    for name in REQUIRED_PRODUCTION_SECRETS:
        value = os.getenv(name, "").strip()
        if not value or value in PLACEHOLDER_SECRETS:
            problems.append(name)
    return problems


def validate_production_settings() -> None:
    """В продакшене останавливает запуск, если ключи небезопасны."""
    if not is_production():
        return

    problems = insecure_production_settings()
    if problems:
        names = ", ".join(problems)
        raise RuntimeError(
            f"APP_ENV=production, но не заданы надёжные значения: {names}. "
            "Укажите в .env на сервере длинные случайные строки, например "
            "результат команды: python -c \"import secrets; print(secrets.token_urlsafe(48))\". "
            "Внимание: если PD_ENCRYPTION_KEY уже использовался, менять его нельзя — "
            "ранее зашифрованные данные ТПМПК перестанут расшифровываться."
        )
