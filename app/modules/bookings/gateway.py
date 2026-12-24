"""Payment gateway boundary.

MockGateway captures instantly (dev/test). A real gateway (Razorpay) will:
  1. create an order on `create_order`, return its id to the client for checkout,
  2. confirm via a signed webhook -> `bookings.service.confirm_payment`.
Never trust the client's success callback; only the verified webhook.
"""
import uuid
from typing import Protocol


class Gateway(Protocol):
    name: str

    def capture(self, amount_paise: int) -> str: ...
    def refund(self, ref: str, amount_paise: int) -> None: ...


class MockGateway:
    name = "mock"

    def capture(self, amount_paise: int) -> str:
        return f"mock_{uuid.uuid4().hex[:24]}"

    def refund(self, ref: str, amount_paise: int) -> None:
        return None


gateway: Gateway = MockGateway()
