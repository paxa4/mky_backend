"""Лимиты генерации грамот (баг 2 из ручной проверки).

Раньше одно правило «12 запросов за 10 минут» действовало и на пакетную генерацию,
и на выдачу по одной, и на предпросмотр Excel: методист упирался в него на 13-й грамоте.
"""

from rate_limit import InMemoryRateLimiter, find_rate_limit_rule


def _allowed_in_window(method, path, attempts):
    rule = find_rate_limit_rule(method, path)
    limiter = InMemoryRateLimiter([rule])
    return sum(1 for _ in range(attempts) if limiter.hit(rule, "203.0.113.5", now=1000.0)[0])


def test_single_certificates_are_not_limited_to_twelve():
    assert _allowed_in_window("POST", "/certificates/manual", 40) == 40
    assert _allowed_in_window("POST", "/certificates/generate", 40) == 40


def test_excel_preview_has_its_own_limit():
    assert _allowed_in_window("POST", "/certificates/excel/inspect", 30) == 30


def test_batch_generation_stays_strict():
    assert _allowed_in_window("POST", "/certificates/batch", 20) == 12


def test_single_and_batch_do_not_share_a_counter():
    batch = find_rate_limit_rule("POST", "/certificates/batch")
    single = find_rate_limit_rule("POST", "/certificates/manual")
    inspect = find_rate_limit_rule("POST", "/certificates/excel/inspect")
    assert len({batch.name, single.name, inspect.name}) == 3
