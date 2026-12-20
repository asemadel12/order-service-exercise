"""Everything we ask of the fulfilment provider goes through here."""

import hashlib
import json
import math
import threading
import time
from itertools import count

import provider

from app import config, log, pricing

INLINE_WAIT_LIMIT = 2
_create_lock = threading.Lock()
_cooldown_until = 0.0


class OutOfStock(Exception):
    pass


class RequestConflict(Exception):
    pass


class ProviderUnavailable(Exception):
    def __init__(self, retry_after: int | None = None) -> None:
        super().__init__("Could not reach the fulfilment provider")
        self.retry_after = retry_after


def _create(reference: str, customer_id: str, items: list[dict], amount_cents: int):
    """Observe the shared cooldown and serialize calls that can extend it."""
    global _cooldown_until
    while True:
        with _create_lock:
            remaining = _cooldown_until - time.monotonic()
            if remaining <= 0:
                reply = provider.create_order(
                    reference, customer_id, items, amount_cents,
                    timeout=config.PROVIDER_TIMEOUT,
                )
                if reply.status == 429:
                    _cooldown_until = time.monotonic() + reply.retry_after
                return reply
            if remaining > INLINE_WAIT_LIMIT:
                raise ProviderUnavailable(math.ceil(remaining))
        time.sleep(remaining)


def place_order(customer_id: str, request_id: str, priced: dict) -> dict:
    """Create or recover a provider order for this purchase."""
    key = json.dumps([customer_id, request_id], ensure_ascii=True)
    base_reference = "purchase-" + hashlib.sha256(key.encode("ascii")).hexdigest()
    items = [
        {"sku": line["sku"], "quantity": line["quantity"]} for line in priced["lines"]
    ]
    amount_cents = pricing.to_cents(priced["total"])

    for version in count():
        reference = f"{base_reference}-{version}" if version else base_reference
        order = _place_with_reference(reference, customer_id, items, amount_cents)
        if order["customer_id"] != customer_id:
            raise ProviderUnavailable()
        if pricing.merge_quantities(order["items"]) != pricing.merge_quantities(items):
            raise RequestConflict()
        if order["status"] == "cancelled":
            # A missing local purchase can have a cancelled attempt after compensation.
            if order["amount_cents"] != 0:
                cancel_and_refund(order["id"])
            continue
        if order["status"] == "live" and order["amount_cents"] == amount_cents:
            return order
        raise ProviderUnavailable()


def _place_with_reference(
    reference: str, customer_id: str, items: list[dict], amount_cents: int,
) -> dict:
    for attempt in range(1, config.MAX_ATTEMPTS + 1):
        try:
            reply = _create(reference, customer_id, items, amount_cents)
        except provider.ProviderTimeout:
            log.warn("provider", "timeout", reference=reference, attempt=attempt)
            try:
                lookup = provider.find_order(reference)
            except provider.ProviderTimeout:
                lookup = None
            if lookup is not None and lookup.status == 200:
                return lookup.body["order"]
            if attempt < config.MAX_ATTEMPTS:
                time.sleep(config.RETRY_PAUSE)
            continue

        log.info("provider", "create_reply", attempt=attempt, reference=reference,
                 customer=customer_id, status=reply.status)
        if reply.status == 200:
            return reply.body["order"]
        if reply.status == 409 and reply.body.get("error") == "duplicate_reference":
            return reply.body["order"]
        if reply.status == 422:
            release_hold(reference)
            if reply.body.get("error") == "insufficient_stock":
                raise OutOfStock(reply.body.get("sku"))
            raise ProviderUnavailable()
        if reply.status == 429:
            if reply.retry_after > INLINE_WAIT_LIMIT or attempt == config.MAX_ATTEMPTS:
                raise ProviderUnavailable(math.ceil(reply.retry_after))
        elif attempt < config.MAX_ATTEMPTS:
            time.sleep(config.RETRY_PAUSE)

    raise ProviderUnavailable()


def release_hold(reference: str) -> None:
    reply = provider.release(reference)
    if reply.status != 200:
        log.warn("provider", "release_failed", reference=reference, status=reply.status)
        raise ProviderUnavailable()


def list_orders() -> list[dict]:
    reply = provider.list_orders()
    if reply.status != 200:
        raise ProviderUnavailable()
    return reply.body["orders"]


def list_holds() -> list[dict]:
    reply = provider.list_holds()
    if reply.status != 200:
        raise ProviderUnavailable()
    return reply.body["holds"]


def set_amount(provider_order_id: str, amount_cents: int) -> dict:
    reply = provider.set_amount(provider_order_id, amount_cents)
    if reply.status != 200 or reply.body["order"]["amount_cents"] != amount_cents:
        log.warn("provider", "set_amount_failed", provider_order=provider_order_id,
                 status=reply.status)
        raise ProviderUnavailable()
    return reply.body["order"]


def cancel_and_refund(provider_order_id: str) -> None:
    """Confirm cancellation and refund, including retries after a partial result."""
    reply = provider.get_order(provider_order_id)
    if reply.status != 200:
        raise ProviderUnavailable()
    order = reply.body["order"]
    if order["status"] == "live":
        reply = provider.cancel_order(provider_order_id)
        if reply.status not in (200, 409):
            raise ProviderUnavailable()
        if reply.status == 409:
            reply = provider.get_order(provider_order_id)
        if reply.status != 200 or reply.body["order"]["status"] != "cancelled":
            raise ProviderUnavailable()
        order = reply.body["order"]
    if order["status"] != "cancelled":
        raise ProviderUnavailable()
    if order["amount_cents"] != 0:
        set_amount(provider_order_id, 0)


def stock_levels(skus: list[str]) -> dict[str, int]:
    """Units of each product the provider can still sell."""
    return {sku: provider.stock(sku) for sku in skus}
