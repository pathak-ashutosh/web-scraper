"""Tests for the per-domain circuit breaker."""

from __future__ import annotations

import time

import pytest

from scraper.core.circuit_breaker import CircuitBreaker, CircuitOpen


class TestCircuitBreaker:
    def test_closed_initially(self, cfg):
        cb = CircuitBreaker(cfg)
        # threshold=2, cooldown=1 (from conftest)
        cb.check("example.com")  # no raise

    def test_opens_after_threshold_failures(self, cfg):
        cb = CircuitBreaker(cfg)
        cb.record_failure("example.com")
        cb.record_failure("example.com")
        with pytest.raises(CircuitOpen) as ei:
            cb.check("example.com")
        assert ei.value.domain == "example.com"
        assert ei.value.retry_after > 0

    def test_success_resets_failure_count(self, cfg):
        cb = CircuitBreaker(cfg)
        cb.record_failure("example.com")
        cb.record_success("example.com")
        cb.record_failure("example.com")
        # only 1 consecutive failure now → still closed
        cb.check("example.com")

    def test_recovers_after_cooldown(self, cfg, monkeypatch):
        cb = CircuitBreaker(cfg)
        cb.record_failure("example.com")
        cb.record_failure("example.com")
        with pytest.raises(CircuitOpen):
            cb.check("example.com")

        # fast-forward time past cooldown
        real = time.time()
        monkeypatch.setattr(time, "time", lambda: real + cfg.circuit_breaker.cooldown_seconds + 1)
        cb.check("example.com")  # should not raise (cooldown elapsed)

    def test_per_domain_isolation(self, cfg):
        cb = CircuitBreaker(cfg)
        cb.record_failure("a.com")
        cb.record_failure("a.com")
        with pytest.raises(CircuitOpen):
            cb.check("a.com")
        cb.check("b.com")  # b.com not affected
