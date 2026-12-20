import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import provider
import pytest

from app import config, db, pricing, repair


def create_historical_order(
    reference: str, customer: str, items: list[dict], amount_cents: int,
) -> str:
    reply = provider.create_order(reference, customer, items, amount_cents)
    assert reply.status == 200
    return reply.body["order"]["id"]


def copy_historical_order(order_id: int, provider_id: str) -> int:
    with sqlite3.connect(config.orders_db()) as connection:
        duplicate = connection.execute(
            "INSERT INTO orders (customer_id, request_id, status, provider_order_id, total, charged, created_at)"
            " SELECT customer_id, request_id, status, ?, total, charged, created_at FROM orders WHERE id = ?",
            (provider_id, order_id),
        ).lastrowid
        connection.execute(
            "INSERT INTO order_lines (order_id, sku, quantity, unit_price, line_total)"
            " SELECT ?, sku, quantity, unit_price, line_total FROM order_lines WHERE order_id = ?",
            (duplicate, order_id),
        )
        return duplicate


def test_repair_reconciles_a_different_week(client):
    items = [{"sku": "KETTLE", "quantity": 1}]
    lines = pricing.price_cart(items)["lines"]
    correct_link = create_historical_order("kept", "shopper", items, 1998)
    duplicate_link = create_historical_order("duplicate", "shopper", items, 1998)
    orphan = create_historical_order("orphan", "other", items, 1998)
    kept, _ = db.save_order("shopper", "purchase", correct_link, lines, 19.99, 19.99)
    duplicate = copy_historical_order(kept, duplicate_link)
    refused = provider.create_order(
        "refused", "shopper", items + [{"sku": "GRINDER", "quantity": 1001}], 5000,
    )
    assert refused.status == 422
    assert provider.list_holds().body["holds"][0]["reference"] == "refused"
    with sqlite3.connect(config.orders_db()) as connection:
        connection.execute(
            "INSERT INTO credits (customer_id, amount, note, created_at) VALUES (?, ?, ?, ?)",
            ("shopper", 30, "Original credit", "2026-10-25T00:00:00Z"),
        )

    changes = repair.run()
    assert changes["cancellations"] == 2
    assert changes["charges_adjusted"] == changes["credit_adjustments"] == 1
    assert provider.get_order(correct_link).body["order"]["amount_cents"] == 1999
    for provider_id in (duplicate_link, orphan):
        cancelled = provider.get_order(provider_id).body["order"]
        assert cancelled["status"] == "cancelled"
        assert cancelled["amount_cents"] == 0
    assert provider.list_holds().body["holds"] == []
    assert client.get(f"/orders/{kept}").json()["charged"] == 19.99
    assert client.get(f"/orders/{duplicate}").json()["status"] == "cancelled"
    with sqlite3.connect(config.orders_db()) as connection:
        credits = connection.execute("SELECT amount, note FROM credits ORDER BY id").fetchall()
    assert credits[0] == (30, "Original credit")
    assert credits[1][0] == -5
    assert "Historical repair" in credits[1][1]
    assert client.get("/customers/shopper").json()["credit"] == 25.00
    assert set(repair.run().values()) == {0}


@pytest.mark.parametrize("cancel_oldest", [True, False])
def test_repair_preserves_oldest_order_status_when_duplicate_statuses_differ(
    client, cancel_oldest,
):
    items = [{"sku": "KETTLE", "quantity": 1}]
    lines = pricing.price_cart(items)["lines"]
    oldest_provider = create_historical_order("first", "shopper", items, 1999)
    newer_provider = create_historical_order("later", "shopper", items, 1999)
    oldest, _ = db.save_order("shopper", "purchase", oldest_provider, lines, 19.99, 19.99)
    newer = copy_historical_order(oldest, newer_provider)
    cancelled_id = oldest if cancel_oldest else newer
    cancelled_provider = oldest_provider if cancel_oldest else newer_provider
    assert client.post(f"/orders/{cancelled_id}/cancel").status_code == 200

    repair.run()
    replay = client.post("/orders", json={
        "customer_id": "shopper", "request_id": "purchase", "items": items,
    })
    assert replay.status_code == 200
    assert replay.json()["order_id"] == oldest
    assert replay.json()["status"] == ("cancelled" if cancel_oldest else "confirmed")
    assert replay.json()["charged"] == (0 if cancel_oldest else 19.99)
    assert db.get_order(newer)["status"] == "cancelled"
    assert db.get_order(newer)["charged"] == 0
    assert provider.get_order(cancelled_provider).body["order"]["amount_cents"] == 0
    at_provider = {order["id"]: order for order in provider.list_orders().body["orders"]}
    assert at_provider[newer_provider]["status"] == "cancelled"
    assert at_provider[newer_provider]["amount_cents"] == 0
    assert at_provider[oldest_provider]["status"] == ("cancelled" if cancel_oldest else "live")
    assert at_provider[oldest_provider]["amount_cents"] == (0 if cancel_oldest else 1999)
    assert set(repair.run().values()) == {0}


def test_repair_does_not_repeat_top_up_after_local_write_failure(client, monkeypatch):
    items = [{"sku": "TEA-GREEN", "quantity": 3}]
    provider_id = create_historical_order("underpaid", "shopper", items, 1201)
    historical_lines = [{"sku": "TEA-GREEN", "quantity": 3, "unit_price": 4.45, "line_total": 12.01}]
    order_id, _ = db.save_order("shopper", "request", provider_id, historical_lines, 12.01, 12.01)
    real_set_amount = provider.set_amount
    payment_changes = []

    def record_payment(provider_id, cents):
        payment_changes.append((provider_id, cents))
        return real_set_amount(provider_id, cents)

    def fail_write(*args):
        raise sqlite3.OperationalError("simulated interruption")

    monkeypatch.setattr(provider, "set_amount", record_payment)
    with monkeypatch.context() as patch:
        patch.setattr(db, "update_repaired_order", fail_write)
        with pytest.raises(sqlite3.OperationalError, match="simulated interruption"):
            repair.run()

    assert repair.run()["local_orders"] == 1
    assert db.get_order(order_id)["charged"] == 12.03
    assert set(repair.run().values()) == {0}
    assert payment_changes == [(provider_id, 1203)]


def test_repair_stops_before_mutating_provider_on_a_conflicting_link(client):
    items = [{"sku": "KETTLE", "quantity": 1}]
    provider_id = create_historical_order("other-purchase", "other", items, 1998)
    db.save_order("shopper", "request", provider_id, pricing.price_cart(items)["lines"], 19.99, 19.99)

    with pytest.raises(repair.RepairConflict, match="no matching linked provider order"):
        repair.run()
    orders = provider.list_orders().body["orders"]
    assert len(orders) == 1
    assert orders[0]["amount_cents"] == 1998
    assert orders[0]["status"] == "live"


def test_repair_cli_is_idempotent_on_the_supplied_data(tmp_path):
    root = Path(__file__).resolve().parents[1]
    paths = {}
    for env_var, filename in (
        ("ORDERS_DB", "orders.db"),
        ("PROVIDER_STATE", "provider-state.json"),
        ("SERVICE_LOG", "service.log"),
    ):
        paths[env_var] = tmp_path / f"test-{filename}"
        shutil.copyfile(root / "data" / "original" / filename, paths[env_var])
    env = {**os.environ, **{name: str(path) for name, path in paths.items()}}
    command = [sys.executable, "-m", "app.repair"]

    first = subprocess.run(command, env=env, cwd=root, check=True, capture_output=True, text=True)
    assert "holds_released=22" in first.stdout
    snapshot = {env_var: path.read_bytes() for env_var, path in paths.items()}
    second = subprocess.run(command, env=env, cwd=root, check=True, capture_output=True, text=True)
    assert "cancellations=0, charges_adjusted=0, holds_released=0, local_orders=0" in second.stdout
    assert {env_var: path.read_bytes() for env_var, path in paths.items()} == snapshot

    with sqlite3.connect(paths["ORDERS_DB"]) as connection:
        confirmed = connection.execute(
            "SELECT provider_order_id, customer_id, total, charged FROM orders WHERE status='confirmed'",
        ).fetchall()
        assert connection.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 446
        assert connection.execute("SELECT COUNT(*) FROM orders WHERE status='cancelled' AND charged != 0").fetchone()[0] == 0
    try:
        provider.use_state_file(str(paths["PROVIDER_STATE"]))
        assert provider.list_holds().body["holds"] == []
        all_orders = provider.list_orders().body["orders"]
        live = {order["id"]: order for order in all_orders if order["status"] == "live"}
        assert len(live) == len(confirmed) == len({row[0] for row in confirmed})
        for provider_id, customer, total, charged in confirmed:
            assert live[provider_id]["customer_id"] == customer
            assert live[provider_id]["amount_cents"] == pricing.to_cents(total) == pricing.to_cents(charged)
        assert all(order["amount_cents"] == 0 for order in all_orders if order["status"] == "cancelled")
    finally:
        provider.reset()
