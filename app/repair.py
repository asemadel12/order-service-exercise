"""Reconcile the configured order database and provider while the service is stopped.

Run with `uv run python -m app.repair`.
"""

import sys
from dataclasses import dataclass

from app import db, log, pricing, provider_client
from app.catalog import PRODUCTS


class RepairConflict(Exception):
    """A purchase could not safely be matched to the provider."""


@dataclass
class OrderRepair:
    order: dict
    priced: dict
    keep_live: bool


def _plan_orders(
    orders: list[dict], at_provider: dict[str, dict],
) -> tuple[list[OrderRepair], dict[str, int]]:
    canonical: dict[tuple[str, str], dict[str, int]] = {}
    provider_owners: dict[str, tuple[str, str]] = {}
    repairs = []
    live_targets = {}
    for order in orders:
        order_id = order["order_id"]
        provider_id = order["provider_order_id"]
        purchase = (order["customer_id"], order["request_id"])
        quantities = pricing.merge_quantities(order["lines"])
        linked = at_provider.get(provider_id)
        if (linked is None or linked["customer_id"] != order["customer_id"]
                or pricing.merge_quantities(linked["items"]) != quantities):
            raise RepairConflict(f"Order {order_id} has no matching linked provider order")
        if provider_owners.setdefault(provider_id, purchase) != purchase:
            raise RepairConflict(f"Provider order {provider_id} is linked to distinct purchases")
        if order["status"] not in ("confirmed", "cancelled"):
            raise RepairConflict(f"Order {order_id} has an unknown status")
        if not quantities or any(sku not in PRODUCTS or count < 1 for sku, count in quantities.items()):
            raise RepairConflict(f"Order {order_id} has invalid items")

        first = purchase not in canonical
        if canonical.setdefault(purchase, quantities) != quantities:
            raise RepairConflict(f"Order {order_id} has a different cart for the same purchase")
        priced = pricing.price_cart(order["lines"])
        keep_live = first and order["status"] == "confirmed" and linked["status"] == "live"
        repairs.append(OrderRepair(order, priced, keep_live))
        if keep_live:
            live_targets[provider_id] = pricing.to_cents(priced["total"])
    return repairs, live_targets


def run() -> dict[str, int]:
    """Apply only outstanding changes, using absolute provider amounts for retries."""
    db.init()
    at_provider = {order["id"]: order for order in provider_client.list_orders()}
    if any(order["status"] not in ("live", "cancelled") for order in at_provider.values()):
        raise RepairConflict("The provider returned an unknown order status")
    repairs, live_targets = _plan_orders(db.orders_for_repair(), at_provider)
    holds = provider_client.list_holds()
    changes = {"cancellations": 0, "charges_adjusted": 0, "holds_released": 0,
               "local_orders": 0, "credit_adjustments": 0}

    for provider_id, order in at_provider.items():
        if provider_id not in live_targets and (order["status"] == "live" or order["amount_cents"] != 0):
            provider_client.cancel_and_refund(provider_id)
            changes["cancellations"] += 1
            log.info("repair", "cancel_and_refund", provider_order=provider_id,
                     previous_amount_cents=order["amount_cents"])

    for hold in holds:
        provider_client.release_hold(hold["reference"])
        changes["holds_released"] += 1
        log.info("repair", "release", reference=hold["reference"])

    def amount_difference(provider_id: str) -> int:
        return live_targets[provider_id] - at_provider[provider_id]["amount_cents"]

    # Refund overpayments before collecting any confirmed underpayment.
    for provider_id in sorted(live_targets, key=amount_difference):
        previous = at_provider[provider_id]["amount_cents"]
        target = live_targets[provider_id]
        if previous != target:
            provider_client.set_amount(provider_id, target)
            changes["charges_adjusted"] += 1
            log.info("repair", "set_amount", provider_order=provider_id,
                     previous_amount_cents=previous, amount_cents=target)

    for entry in repairs:
        order, priced = entry.order, entry.priced
        status = "confirmed" if entry.keep_live else "cancelled"
        total = priced["total"]
        charged = total if entry.keep_live else 0
        lines = priced["lines"] if order["lines"] != priced["lines"] else None
        if lines is not None or (status, total, charged) != (order["status"], order["total"], order["charged"]):
            db.update_repaired_order(order["order_id"], status, total, charged, lines)
            changes["local_orders"] += 1

    corrections = db.cap_existing_credits()
    changes["credit_adjustments"] = len(corrections)
    for customer_id, cents in corrections:
        log.info("repair", "credit_adjustment", customer=customer_id, amount_cents=cents)
    return changes


def main() -> int:
    try:
        changes = run()
    except (RepairConflict, provider_client.ProviderUnavailable) as error:
        print(f"Repair stopped: {error}", file=sys.stderr)
        return 1
    print("Repair complete " + ", ".join(f"{name}={count}" for name, count in changes.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
