from __future__ import annotations

import ipaddress
import math
import os
import time
from collections import deque
from dataclasses import dataclass
from threading import Lock
from typing import Iterable

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware


SENSITIVE_METHODS = ("POST", "PUT", "PATCH", "DELETE")


@dataclass(frozen=True)
class RateLimitRule:
    name: str
    limit: int
    window_seconds: int
    methods: tuple[str, ...] | None = None
    exact_paths: tuple[str, ...] = ()
    prefixes: tuple[str, ...] = ()

    def matches(self, method: str, path: str) -> bool:
        if self.methods is not None and method.upper() not in {item.upper() for item in self.methods}:
            return False

        normalized_path = _normalize_path(path)
        if any(_same_path(normalized_path, exact_path) for exact_path in self.exact_paths):
            return True
        return any(normalized_path.startswith(_normalize_path(prefix)) for prefix in self.prefixes)


DEFAULT_RATE_LIMIT_RULES: tuple[RateLimitRule, ...] = (
    RateLimitRule(
        name="auth",
        limit=10,
        window_seconds=60,
        methods=("POST",),
        exact_paths=(
            "/auth/login",
            "/auth/register",
            "/auth/resend-verification",
            "/auth/verify-email",
            "/auth/forgot-password",
            "/auth/reset-password",
            "/auth/change-password",
        ),
    ),
    RateLimitRule(
        name="tpmpk_appointment",
        limit=5,
        window_seconds=10 * 60,
        methods=("POST",),
        exact_paths=("/api/tpmpk/zapis",),
    ),
    # Подача практики доступна без входа; без лимита можно было завалить очередь
    # модерации и журнал аудита заявками.
    RateLimitRule(
        name="practice_submission",
        limit=10,
        window_seconds=60 * 60,
        methods=("POST",),
        exact_paths=("/api/practices/submit",),
    ),
    RateLimitRule(
        name="tpmpk_slot_locks",
        limit=30,
        window_seconds=60,
        methods=("POST", "DELETE"),
        exact_paths=("/api/tpmpk/slot-locks",),
    ),
    RateLimitRule(
        name="uploads",
        limit=20,
        window_seconds=60,
        methods=("POST",),
        prefixes=(
            "/certificates/upload-",
            "/api/admin/articles/upload-",
            "/api/admin/news/upload-",
            "/api/admin/dom-uchitelya/news/upload-",
        ),
    ),
    # Генерация грамот: раньше одно правило 12 / 10 мин на всё сразу — методист, выдающий
    # грамоты по одной, упирался в лимит уже на 13-й, а предпросмотр Excel тоже его тратил.
    # Тяжёлую пакетную генерацию ограничиваем строго, одиночную и предпросмотр — мягче.
    RateLimitRule(
        name="certificate_batch",
        limit=12,
        window_seconds=10 * 60,
        methods=("POST",),
        exact_paths=("/certificates/batch",),
    ),
    RateLimitRule(
        name="certificate_single",
        limit=120,
        window_seconds=10 * 60,
        methods=("POST",),
        exact_paths=(
            "/certificates/generate",
            "/certificates/manual",
        ),
    ),
    RateLimitRule(
        name="certificate_excel_inspect",
        limit=60,
        window_seconds=10 * 60,
        methods=("POST",),
        exact_paths=("/certificates/excel/inspect",),
    ),
    RateLimitRule(
        name="admin_mutation",
        limit=120,
        window_seconds=60,
        methods=SENSITIVE_METHODS,
        prefixes=(
            "/api/admin/",
            "/api/tpmpk/admin/",
            "/certificates/",
            "/users/",
        ),
    ),
)


def find_rate_limit_rule(
    method: str,
    path: str,
    rules: Iterable[RateLimitRule] = DEFAULT_RATE_LIMIT_RULES,
) -> RateLimitRule | None:
    for rule in rules:
        if rule.matches(method, path):
            return rule
    return None


def rate_limit_enabled_from_env() -> bool:
    value = os.getenv("RATE_LIMIT_ENABLED", "true").strip().lower()
    return value not in {"0", "false", "no", "off"}


class InMemoryRateLimiter:
    def __init__(self, rules: Iterable[RateLimitRule] = DEFAULT_RATE_LIMIT_RULES):
        self.rules = tuple(rules)
        self._attempts: dict[str, deque[float]] = {}
        self._lock = Lock()
        self._max_window = max((rule.window_seconds for rule in self.rules), default=60)
        self._next_cleanup_at = 0.0

    def hit(self, rule: RateLimitRule, identity: str, now: float | None = None) -> tuple[bool, int, int]:
        now = time.monotonic() if now is None else now
        key = f"{rule.name}:{identity}"
        cutoff = now - rule.window_seconds

        with self._lock:
            if now >= self._next_cleanup_at:
                self._cleanup(now)

            attempts = self._attempts.setdefault(key, deque())
            while attempts and attempts[0] <= cutoff:
                attempts.popleft()

            if len(attempts) >= rule.limit:
                retry_after = max(1, math.ceil(attempts[0] + rule.window_seconds - now))
                return False, retry_after, 0

            attempts.append(now)
            remaining = max(0, rule.limit - len(attempts))
            return True, 0, remaining

    def _cleanup(self, now: float) -> None:
        cutoff = now - self._max_window
        for key, attempts in list(self._attempts.items()):
            while attempts and attempts[0] <= cutoff:
                attempts.popleft()
            if not attempts:
                del self._attempts[key]
        self._next_cleanup_at = now + 60


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app,
        rules: Iterable[RateLimitRule] = DEFAULT_RATE_LIMIT_RULES,
        enabled: bool | None = None,
        limiter: InMemoryRateLimiter | None = None,
    ):
        super().__init__(app)
        self.rules = tuple(rules)
        self.enabled = rate_limit_enabled_from_env() if enabled is None else enabled
        self.limiter = limiter or InMemoryRateLimiter(self.rules)

    async def dispatch(self, request: Request, call_next):
        if not self.enabled or request.method.upper() in {"OPTIONS", "HEAD"}:
            return await call_next(request)

        rule = find_rate_limit_rule(request.method, request.url.path, self.rules)
        if rule is None:
            return await call_next(request)

        allowed, retry_after, remaining = self.limiter.hit(rule, _client_identity(request))
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "Слишком много запросов. Попробуйте позже."},
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(rule.limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Rule": rule.name,
                },
            )

        response = await call_next(request)
        response.headers.setdefault("X-RateLimit-Limit", str(rule.limit))
        response.headers.setdefault("X-RateLimit-Remaining", str(remaining))
        response.headers.setdefault("X-RateLimit-Rule", rule.name)
        return response


# Откуда принимаем заголовок X-Real-IP: локальный адрес и внутренние сети Docker,
# то есть наш nginx. Он сам выставляет X-Real-IP = $remote_addr, затирая
# значение от клиента. Можно переопределить: TRUSTED_PROXY_NETWORKS=172.18.0.0/16
DEFAULT_TRUSTED_PROXY_NETWORKS = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7"


def _parse_ip(value: str | None) -> str | None:
    try:
        return str(ipaddress.ip_address((value or "").strip()))
    except ValueError:
        return None


def _is_trusted_proxy(peer_ip: str) -> bool:
    networks = os.getenv("TRUSTED_PROXY_NETWORKS", DEFAULT_TRUSTED_PROXY_NETWORKS)
    address = ipaddress.ip_address(peer_ip)
    for item in networks.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            if address in ipaddress.ip_network(item, strict=False):
                return True
        except ValueError:
            continue
    return False


def client_ip(request: Request) -> str:
    """Настоящий адрес клиента для лимитов.

    X-Forwarded-For не используем: его присылает сам клиент, и подменой можно
    обойти лимит (подбор паролей, спам письмами). X-Real-IP принимаем только
    от нашего прокси; при прямом обращении считаем по адресу соединения.
    """
    peer = request.client.host if request.client and request.client.host else None
    peer_ip = _parse_ip(peer)
    if peer_ip and _is_trusted_proxy(peer_ip) and request.scope.get("headers") is not None:
        real_ip = _parse_ip(request.headers.get("x-real-ip"))
        if real_ip:
            return real_ip
    return peer or "unknown"


_client_identity = client_ip


def _normalize_path(path: str) -> str:
    clean = "/" + str(path or "").strip().lstrip("/")
    return clean.rstrip("/") or "/"


def _same_path(left: str, right: str) -> bool:
    return _normalize_path(left) == _normalize_path(right)
