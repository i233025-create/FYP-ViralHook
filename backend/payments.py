"""
payments.py — The payment provider behind one small interface.

Only this file changes when a real provider is chosen (Safepay, Paddle, Lemon
Squeezy…): it creates a hosted checkout and turns the provider's webhook into
"this checkout was paid / failed". Everything else (plans, limits, usage,
subscriptions) lives in billing.py and does not care which provider is used.

PAYMENT_PROVIDER=demo (default) is a stand-in with NO real money and NO real
gateway: checkout opens our own demo page, where the user picks "pay" or
"fail", which completes the session the way a webhook would.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol

from backend.config import Settings


@dataclass
class CheckoutLink:
    """Where to pay, and with which provider."""

    url: str              # where the browser goes to pay
    provider: str


class PaymentProvider(Protocol):
    """What every payment provider must offer."""

    name: str
    is_demo: bool

    # The page where the user pays for this checkout.
    def checkout_url(self, session_id: str, settings: Settings) -> CheckoutLink: ...


class DemoProvider:
    """No real payments: the frontend's /checkout/demo page plays the provider."""
    name = "demo"
    is_demo = True

    def checkout_url(self, session_id: str, settings: Settings) -> CheckoutLink:
        """The app's own demo checkout page."""
        return CheckoutLink(url=f"{settings.frontend_url}/checkout/demo?session={session_id}", provider=self.name)


def get_provider() -> PaymentProvider:
    """The provider chosen by PAYMENT_PROVIDER."""
    name = os.getenv("PAYMENT_PROVIDER", "demo").strip().lower()
    if name == "demo":
        return DemoProvider()
    raise RuntimeError(f"PAYMENT_PROVIDER={name!r} is not implemented yet (use 'demo')")
