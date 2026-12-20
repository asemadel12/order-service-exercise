from app import clock
from tests.conftest import place


def test_a_customer_sees_their_orders(client):
    place(client, {"KETTLE": 1}, customer_id="cust-7", request_id="a")
    place(client, {"SPOON": 3}, customer_id="cust-7", request_id="b")
    place(client, {"SPOON": 3}, customer_id="cust-8", request_id="a")
    customer = client.get("/customers/cust-7").json()
    assert [order["total"] for order in customer["orders"]] == [19.99, 3.00]
    assert customer["credit"] == 0


def test_shop_credit_adds_up(client):
    client.post("/customers/cust-7/credit", json={"amount": 5, "note": "Late delivery"})
    response = client.post("/customers/cust-7/credit", json={"amount": 2.5, "note": "Broken mug"})
    assert response.json() == {"customer_id": "cust-7", "credit": 7.50}
    assert client.get("/customers/cust-7").json()["credit"] == 7.50


def test_the_stock_of_every_product(client):
    place(client, {"KETTLE": 2})
    stock = client.get("/stock").json()
    assert stock["KETTLE"] == 998
    assert stock["TEAPOT"] == 1000


def test_the_daily_report(client):
    place(client, {"KETTLE": 1}, request_id="a")
    place(client, {"TEAPOT": 1, "SPOON": 3}, request_id="b")
    report = client.get("/reports/daily").json()
    assert report == {
        "date": clock.today(),
        "orders": 2,
        "revenue": 44.59,
        "units_sold": {"KETTLE": 1, "TEAPOT": 1, "SPOON": 3},
    }


def test_the_report_for_a_day_without_orders(client):
    report = client.get("/reports/daily", params={"date": "2020-01-01"}).json()
    assert report["orders"] == 0
    assert report["revenue"] == 0


def test_shop_credit_accepts_cap_and_refuses_more(client):
    path = "/customers/cust-7/credit"
    assert client.post(path, json={"amount": 24.99, "note": "First credit"}).status_code == 200
    at_limit = client.post(path, json={"amount": 0.01, "note": "Remaining credit"})
    assert at_limit.json()["credit"] == 25.00
    assert client.post(path, json={"amount": 0.01, "note": "Excess"}).status_code == 409
    assert client.get("/customers/cust-7").json()["credit"] == 25.00


def test_daily_report_ignores_cancelled_orders(client):
    cancelled = place(client, {"KETTLE": 2}, request_id="a").json()
    place(client, {"COFFEE": 1}, request_id="b")
    assert client.post(f'/orders/{cancelled["order_id"]}/cancel').status_code == 200

    assert client.get("/reports/daily").json() == {
        "date": clock.today(),
        "orders": 1,
        "revenue": 6.21,
        "units_sold": {"COFFEE": 1},
    }
