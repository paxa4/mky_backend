"""Лимит запросов нельзя обойти подменой заголовков (п. 7 аудита безопасности).

Раньше адрес клиента брался из X-Forwarded-For, который присылает сам клиент:
меняя заголовок, можно было подбирать пароли без ограничений.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from rate_limit import RateLimitMiddleware, RateLimitRule, client_ip

NGINX_PEER = "172.18.0.5"      # контейнер nginx во внутренней сети Docker
CLIENT_IP = "203.0.113.7"      # настоящий адрес посетителя, его выставляет nginx
DIRECT_PEER = "198.51.100.9"   # кто-то обращается к бэкенду напрямую


def _request(peer, headers=None):
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/auth/login",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": (peer, 12345) if peer else None,
    }
    return Request(scope)


def test_x_forwarded_for_from_client_is_ignored():
    for fake in ["10.0.0.1", "1.2.3.4", "5.6.7.8, 9.9.9.9"]:
        assert client_ip(_request(NGINX_PEER, {"X-Real-IP": CLIENT_IP, "X-Forwarded-For": fake})) == CLIENT_IP
        assert client_ip(_request(DIRECT_PEER, {"X-Forwarded-For": fake})) == DIRECT_PEER


def test_x_real_ip_is_trusted_only_from_our_proxy():
    assert client_ip(_request(NGINX_PEER, {"X-Real-IP": CLIENT_IP})) == CLIENT_IP
    assert client_ip(_request("127.0.0.1", {"X-Real-IP": CLIENT_IP})) == CLIENT_IP
    # прямой запрос с публичного адреса: заголовку не верим
    assert client_ip(_request(DIRECT_PEER, {"X-Real-IP": "10.9.9.9"})) == DIRECT_PEER


@pytest.mark.parametrize("bad", ["", "   ", "not-an-ip", "1.2.3.4, 5.6.7.8", "999.1.1.1"])
def test_invalid_x_real_ip_falls_back_to_peer(bad):
    assert client_ip(_request(NGINX_PEER, {"X-Real-IP": bad})) == NGINX_PEER


def test_no_client_info():
    assert client_ip(_request(None)) == "unknown"


def test_trusted_networks_can_be_configured(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_NETWORKS", "10.1.0.0/16")
    assert client_ip(_request("10.1.2.3", {"X-Real-IP": CLIENT_IP})) == CLIENT_IP
    assert client_ip(_request(NGINX_PEER, {"X-Real-IP": CLIENT_IP})) == NGINX_PEER


def _limited_client():
    app = FastAPI()
    app.add_middleware(
        RateLimitMiddleware,
        rules=(RateLimitRule(name="auth", limit=3, window_seconds=60, methods=("POST",), exact_paths=("/auth/login",)),),
        enabled=True,
    )

    @app.post("/auth/login")
    def login():
        return {"ok": True}

    return TestClient(app)


@pytest.mark.parametrize("header", ["X-Forwarded-For", "X-Real-IP"])
def test_rotating_spoofed_header_still_gets_429(header):
    """Сценарий из аудита: разные X-Forwarded-For с одного адреса получают 429."""
    client = _limited_client()
    codes = [client.post("/auth/login", headers={header: f"10.0.0.{i}"}).status_code for i in range(1, 6)]
    assert codes == [200, 200, 200, 429, 429]


def test_assistant_guest_limit_uses_real_client_ip():
    from routers.assistant import _rate_limit_key

    first = _rate_limit_key(_request(NGINX_PEER, {"X-Real-IP": "203.0.113.1"}), None)
    second = _rate_limit_key(_request(NGINX_PEER, {"X-Real-IP": "203.0.113.2"}), None)
    spoofed = _rate_limit_key(_request(NGINX_PEER, {"X-Real-IP": "203.0.113.1", "X-Forwarded-For": "1.1.1.1"}), None)
    # разные посетители за nginx — разные лимиты, а не один общий на всех гостей
    assert first != second
    assert first == spoofed
