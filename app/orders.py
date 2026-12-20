"""Creates and cancels orders."""

import sqlite3
from threading import Lock

from app import db, log, pricing, provider_client
from app.provider_client import OutOfStock, ProviderUnavailable, RequestConflict

# A fixed set of locks keeps a purchase's save and refund from racing a replay.
_purchase_locks = tuple(Lock() for _ in range(64))


class NoSuchOrder(Exception):
    pass


class OrderStorageUnavailable(Exception):
    pass


def create_order(customer_id: str, request_id: str, items: list[dict]) -> tuple[dict, bool]:
    """Returns (order, created). created is False if the order already existed."""
    log.info("orders", "request", customer=customer_id, request_id=request_id,
             items=",".join("%s:%d" % (item["sku"], item["quantity"]) for item in items))

    lock = _purchase_locks[hash((customer_id, request_id)) % len(_purchase_locks)]
    with lock:
        return _create_order(customer_id, request_id, items)


def _create_order(customer_id: str, request_id: str, items: list[dict]) -> tuple[dict, bool]:
    existing = db.find_order(customer_id, request_id)
    if existing is not None:
        if pricing.merge_quantities(items) != pricing.merge_quantities(existing["lines"]):
            raise RequestConflict()
        log.info("orders", "seen_before", order=existing["order_id"])
        return existing, False

    priced = pricing.price_cart(items)
    try:
        provider_order = provider_client.place_order(customer_id, request_id, priced)
    except OutOfStock as refused:
        log.info("orders", "refused", reason="out_of_stock", sku=refused)
        raise
    except ProviderUnavailable:
        log.error("orders", "failed", reason="provider_unavailable", customer=customer_id, request_id=request_id)
        raise

    try:
        order_id, created = db.save_order(
            customer_id, request_id, provider_order["id"], priced["lines"],
            priced["total"], provider_order["amount_cents"] / 100,
        )
    except sqlite3.Error as error:
        return _resolve_failed_save(customer_id, request_id, provider_order["id"], error)
    if created:
        log.info("orders", "stored", order=order_id, total=priced["total"], provider_order=provider_order["id"])
    return db.get_order(order_id), created


def _resolve_failed_save(
    customer_id: str, request_id: str, provider_order_id: str, error: sqlite3.Error,
) -> tuple[dict, bool]:
    try:
        saved = db.find_order(customer_id, request_id)
        if saved is not None and saved["provider_order_id"] == provider_order_id:
            return saved, True
        provider_client.cancel_and_refund(provider_order_id)
    except (sqlite3.Error, ProviderUnavailable) as reconciliation_error:
        log.error("orders", "reconciliation_required", customer=customer_id,
                  request_id=request_id, provider_order=provider_order_id,
                  error=type(reconciliation_error).__name__)
        raise OrderStorageUnavailable() from reconciliation_error
    log.warn("orders", "save_failed_refunded", customer=customer_id,
             request_id=request_id, provider_order=provider_order_id)
    raise OrderStorageUnavailable() from error


def cancel_order(order_id: int) -> dict:
    """The customer changed their mind. Cancelling twice is fine."""
    order = db.get_order(order_id)
    if order is None:
        raise NoSuchOrder()
    if order["status"] == "cancelled":
        return order
    provider_client.cancel_and_refund(order["provider_order_id"])
    db.mark_cancelled(order_id)
    log.info("orders", "cancelled", order=order_id)
    return db.get_order(order_id)
