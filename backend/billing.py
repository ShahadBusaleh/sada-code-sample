"""Usage metering, reduced to a no-op for this code sample.

The full project meters every collector and LLM call per tenant against a prepaid plan. That
subscription and payment code is left out of this sample, so every check here allows the call
and nothing is recorded. The function names are kept so the agents read exactly as written.
"""

from __future__ import annotations

from datetime import datetime


def record(tenant_id: str, metric: str, quantity: int, now: datetime | None = None, conn=None) -> None:
    """Would add `quantity` of `metric` to the tenant's usage. Not metered in this sample."""


def can_spend(tenant_id: str, usd: float = 0.0) -> bool:
    return True


def can_collect(tenant_id: str, usd: float = 0.0) -> bool:
    return True


def has_access(tenant_id: str) -> bool:
    return True


def data_left(tenant_id: str) -> int | None:
    return None  # None = no cap


def units_left(tenant_id: str, metric: str) -> int | None:
    return None


def max_accounts(tenant_id: str) -> int | None:
    return None


def llm_block(tenant_id: str, new_request: bool) -> str | None:
    return None  # None = the call may go ahead
