"""Per-domain circuit breaker.

Closed (normal) -> Open after N consecutive failures -> Closed once cooldown elapses.
We keep it 2-state for simplicity; a half-open probe state can be added later.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from scraper.config import Config


@dataclass
class _DomainState:
    consecutive_failures: int = 0
    opened_at: float | None = None


class CircuitOpen(Exception):
    def __init__(self, domain: str, retry_after: float):
        super().__init__(f"circuit open for {domain}, retry in {retry_after:.0f}s")
        self.domain = domain
        self.retry_after = retry_after


class CircuitBreaker:
    def __init__(self, config: Config):
        self.config = config
        self._state: dict[str, _DomainState] = {}

    def _get(self, domain: str) -> _DomainState:
        st = self._state.get(domain)
        if st is None:
            st = _DomainState()
            self._state[domain] = st
        return st

    def check(self, domain: str) -> None:
        st = self._get(domain)
        if st.opened_at is None:
            return
        elapsed = time.time() - st.opened_at
        if elapsed >= self.config.circuit_breaker.cooldown_seconds:
            # cooldown over -> close
            st.opened_at = None
            st.consecutive_failures = 0
            return
        raise CircuitOpen(domain, self.config.circuit_breaker.cooldown_seconds - elapsed)

    def record_success(self, domain: str) -> None:
        st = self._get(domain)
        st.consecutive_failures = 0
        st.opened_at = None

    def record_failure(self, domain: str) -> None:
        st = self._get(domain)
        st.consecutive_failures += 1
        if st.consecutive_failures >= self.config.circuit_breaker.failure_threshold:
            st.opened_at = time.time()
