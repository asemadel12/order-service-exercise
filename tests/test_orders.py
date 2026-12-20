import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import provider

from app import db, provider_client, repair
from tests.conftest import place


def test_an_order_is_created(client):
    response = place(client, {"TEAPOT": 1, "TEA-BLACK": 2})
    assert response.status_code == 201
    order = response.json()
    assert order["status"] == "confirmed"
    assert order["total"] == 29.20
    assert order["charged"] == 29.20
    assert [line["sku"] for line in order["lines"]] == ["TEAPOT", "TEA-BLACK"]


def test_the_provider_gets_the_order(client):
    order = place(client, {"TEAPOT": 1}).json()
    at_provider = provider.get_order(order["provider_order_id"]).body["order"]
    assert at_provider["items"] == [{"sku": "TEAPOT", "quantity": 1}]
    assert at_provider["amount_cents"] == 2160
    assert at_provider["status"] == "live"


def test_kettle_amount_is_sent_and_stored_as_1999_cents(client):
    order = place(client, {"KETTLE": 1}).json()
    at_provider = provider.get_order(order["provider_order_id"]).body["order"]
    assert at_provider["amount_cents"] == 1999
    assert order["charged"] == order["total"] == 19.99


def test_the_same_request_again_returns_the_same_order(client):
    first = place(client, {"GRINDER": 1})
    second = place(client, {"GRINDER": 1})
    assert second.status_code == 200
    assert second.json()["order_id"] == first.json()["order_id"]
    assert len(provider.list_orders().body["orders"]) == 1


def test_two_customers_can_use_the_same_request_id(client):
    first = place(client, {"GRINDER": 1}, customer_id="cust-1", request_id="abc")
    second = place(client, {"GRINDER": 1}, customer_id="cust-2", request_id="abc")
    assert second.status_code == 201
    assert second.json()["order_id"] != first.json()["order_id"]


def test_an_order_can_be_read_back(client):
    order = place(client, {"MUG-SMALL": 2}).json()
    assert client.get("/orders/%d" % order["order_id"]).json() == order


def test_an_order_that_does_not_exist(client):
    assert client.get("/orders/99999").status_code == 404


def test_out_of_stock(client):
    provider.reset(stock={"GRINDER": 1})
    response = place(client, {"GRINDER": 2})
    assert response.status_code == 409


def test_one_timeout_and_the_order_still_goes_through(client):
    provider.set_plan(["timeout", "ok"])
    response = place(client, {"KETTLE": 1})
    assert response.status_code == 201
    assert response.json()["status"] == "confirmed"
    assert len(provider.calls()) == 1
    assert len(provider.list_orders().body["orders"]) == 1


def test_the_provider_keeps_timing_out(client, monkeypatch):
    references = []

    def unreachable(reference, *args, **kwargs):
        references.append(reference)
        raise provider.ProviderTimeout()

    monkeypatch.setattr(provider, "create_order", unreachable)
    assert place(client, {"KETTLE": 1}).status_code == 503
    assert len(references) == 3
    assert len(set(references)) == 1
    assert provider.list_orders().body["orders"] == []


def test_a_short_wait_when_the_provider_is_busy(client):
    provider.set_plan([("busy", 0.01), "ok"])
    assert place(client, {"KETTLE": 1}).status_code == 201


def test_cancelling_an_order(client):
    order = place(client, {"GRINDER": 1}).json()
    assert provider.stock("GRINDER") == 999

    cancelled = client.post("/orders/%d/cancel" % order["order_id"]).json()
    assert cancelled["status"] == "cancelled"
    assert cancelled["charged"] == 0
    at_provider = provider.get_order(order["provider_order_id"]).body["order"]
    assert at_provider["status"] == "cancelled"
    assert at_provider["amount_cents"] == 0
    assert provider.stock("GRINDER") == 1000


def test_cancelling_twice_is_fine(client):
    order = place(client, {"GRINDER": 1}).json()
    client.post("/orders/%d/cancel" % order["order_id"])
    assert client.post("/orders/%d/cancel" % order["order_id"]).status_code == 200


def test_reordered_and_split_cart_is_the_same_request(client):
    first = place(client, {"TEAPOT": 1, "SPOON": 3})
    second = client.post("/orders", json={
        "customer_id": "cust-1", "request_id": "req-1", "items": [
            {"sku": "SPOON", "quantity": 1},
            {"sku": "TEAPOT", "quantity": 1},
            {"sku": "SPOON", "quantity": 2},
        ],
    })
    assert second.status_code == 200
    assert second.json() == first.json()
    assert len(provider.calls()) == 1


def test_same_request_with_changed_cart_is_conflict(client):
    assert place(client, {"GRINDER": 1}).status_code == 201
    assert place(client, {"GRINDER": 2}).status_code == 409
    assert len(provider.calls()) == 1


def test_refused_cart_releases_partial_hold(client):
    provider.reset(stock={"KETTLE": 1, "GRINDER": 0})
    assert place(client, {"KETTLE": 1, "GRINDER": 1}).status_code == 409
    assert provider.stock("KETTLE") == 1
    assert provider.list_holds().body["holds"] == []
    assert place(client, {"KETTLE": 1, "GRINDER": 1}).status_code == 409
    assert provider.stock("KETTLE") == 1


def fail_insert_lines(*args):
    raise sqlite3.OperationalError("simulated local write failure")


def test_save_failure_refunds_without_a_client_retry(client, monkeypatch):
    monkeypatch.setattr(db, "_insert_lines", fail_insert_lines)
    assert place(client, {"TEAPOT": 1}).status_code == 503

    assert client.get("/customers/cust-1").json()["orders"] == []
    charged_orders = provider.list_orders().body["orders"]
    assert len(charged_orders) == 1
    assert charged_orders[0]["status"] == "cancelled"
    assert charged_orders[0]["amount_cents"] == 0
    assert provider.stock("TEAPOT") == 1000


def test_can_retry_same_purchase_after_save_failure_and_refund(client, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(db, "_insert_lines", fail_insert_lines)
        assert place(client, {"TEAPOT": 1}).status_code == 503

    assert place(client, {"TEAPOT": 2}).status_code == 409
    assert place(client, {"TEAPOT": 1}).status_code == 201
    assert place(client, {"TEAPOT": 1}).status_code == 200
    orders = provider.list_orders().body["orders"]
    assert sorted((order["status"], order["amount_cents"]) for order in orders) == [
        ("cancelled", 0), ("live", 2160),
    ]


def test_save_error_after_commit_does_not_refund_a_saved_order(client, monkeypatch):
    actual_save = db.save_order

    def fail_after_commit(*args):
        actual_save(*args)
        raise sqlite3.OperationalError("simulated lost commit acknowledgement")

    monkeypatch.setattr(db, "save_order", fail_after_commit)
    created = place(client, {"TEAPOT": 1})
    assert created.status_code == 201
    assert place(client, {"TEAPOT": 1}).json() == created.json()
    at_provider = provider.get_order(created.json()["provider_order_id"]).body["order"]
    assert at_provider["status"] == "live"
    assert at_provider["amount_cents"] == 2160


def test_repair_completes_failed_refund_without_a_client_retry(client, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(db, "_insert_lines", fail_insert_lines)
        patch.setattr(provider, "set_amount", lambda *_: SimpleNamespace(status=503))
        assert place(client, {"TEAPOT": 1}).status_code == 503

    at_provider = provider.list_orders().body["orders"][0]
    assert at_provider["status"] == "cancelled"
    assert at_provider["amount_cents"] == 2160
    assert repair.run()["cancellations"] == 1
    assert provider.get_order(at_provider["id"]).body["order"]["amount_cents"] == 0
    assert set(repair.run().values()) == {0}


def test_a_long_wait_blocks_other_customers_without_calling_provider(client, monkeypatch):
    current = 100.0
    monkeypatch.setattr(provider_client, "time", SimpleNamespace(monotonic=lambda: current))
    provider.set_plan([("busy", 5.25)])

    first = place(client, {"TEAPOT": 1})
    assert first.status_code == 503
    assert first.headers["Retry-After"] == "6"
    current += 1
    second = place(client, {"TEAPOT": 1}, customer_id="cust-2")
    assert second.status_code == 503
    assert second.headers["Retry-After"] == "5"
    assert len(provider.calls()) == 1


def test_refund_failure_can_be_retried_after_provider_cancelled(client, monkeypatch):
    order = place(client, {"TEAPOT": 1}).json()
    path = f'/orders/{order["order_id"]}'
    with monkeypatch.context() as patch:
        patch.setattr(provider, "set_amount", lambda *_: SimpleNamespace(status=503))
        assert client.post(f"{path}/cancel").status_code == 503
        assert client.get(path).json()["charged"] == 21.60
        assert provider.get_order(order["provider_order_id"]).body["order"]["status"] == "cancelled"

    assert client.post(f"{path}/cancel").json()["charged"] == 0
    assert provider.get_order(order["provider_order_id"]).body["order"]["amount_cents"] == 0


def test_concurrent_identical_requests_create_one_purchase(client):
    both_clients = Barrier(2, timeout=5)

    def place_together():
        both_clients.wait()
        return place(client, {"KETTLE": 1})

    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(place_together) for _ in range(2)]
        responses = [request.result() for request in requests]
    assert sorted(response.status_code for response in responses) == [200, 201]
    assert responses[0].json() == responses[1].json()
    assert len(client.get("/customers/cust-1").json()["orders"]) == 1
    assert len(provider.list_orders().body["orders"]) == 1
    assert len(provider.calls()) == 1
