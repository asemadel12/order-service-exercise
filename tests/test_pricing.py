def price(client, items):
    cart = [{"sku": sku, "quantity": quantity} for sku, quantity in items.items()]
    response = client.post("/price", json={"items": cart})
    assert response.status_code == 200
    return response.json()


def test_a_single_item_costs_its_price(client):
    assert price(client, {"KETTLE": 1})["total"] == 19.99


def test_items_without_a_deal_add_up(client):
    assert price(client, {"KETTLE": 1, "TEA-BLACK": 2, "GRINDER": 1})["total"] == 62.49


def test_percent_off(client):
    assert price(client, {"TEAPOT": 1})["total"] == 21.60


def test_three_teaspoons_for_three(client):
    assert price(client, {"SPOON": 3})["total"] == 3.00


def test_a_fourth_teaspoon_costs_the_normal_price(client):
    assert price(client, {"SPOON": 4})["total"] == 4.20


def test_buy_two_mugs_get_the_cheapest_free(client):
    priced = price(client, {"MUG-LARGE": 2, "MUG-SMALL": 1})
    assert priced["total"] == 17.00


def test_two_mugs_are_not_enough_for_the_deal(client):
    assert price(client, {"MUG-LARGE": 1, "MUG-MEDIUM": 1})["total"] == 14.50


def test_the_total_is_the_sum_of_the_lines(client):
    priced = price(client, {"KETTLE": 1, "TEAPOT": 2, "SPOON": 5})
    assert priced["total"] == round(sum(line["line_total"] for line in priced["lines"]), 2)


def test_a_product_listed_twice_becomes_one_line(client):
    response = client.post("/price", json={"items": [{"sku": "TEA-BLACK", "quantity": 1},
                                                    {"sku": "TEA-BLACK", "quantity": 2}]})
    assert response.json()["lines"] == [
        {"sku": "TEA-BLACK", "quantity": 3, "unit_price": 3.80, "line_total": 11.40}
    ]


def test_an_unknown_product_is_refused(client):
    response = client.post("/price", json={"items": [{"sku": "SAMOVAR", "quantity": 1}]})
    assert response.status_code == 422
import pytest




def test_percent_off_rounds_each_unit_half_up(client):
    result = price(client, {"TEA-GREEN": 3, "COFFEE": 4, "FILTERS": 2})
    assert [line["line_total"] for line in result["lines"]] == [12.03, 24.84, 3.16]
    assert result["total"] == 40.03


def test_multiple_free_mugs_are_allocated_to_the_cheapest_units(client):
    result = price(client, {"MUG-LARGE": 4, "MUG-SMALL": 1, "MUG-MEDIUM": 1})
    assert [line["line_total"] for line in result["lines"]] == [34.00, 0, 0]
    assert result["total"] == 34.00
    assert price(client, {"MUG-MEDIUM": 6})["total"] == 24.00


@pytest.mark.parametrize("path", ["/price", "/orders"])
def test_combined_quantity_is_bounded(client, path):
    cart = {
        "customer_id": "cust-1", "request_id": "req-1",
        "items": [{"sku": "KETTLE", "quantity": 500}, {"sku": "KETTLE", "quantity": 501}],
    }
    assert client.post(path, json=cart).status_code == 422
    cart["items"][1]["quantity"] = 500
    response = client.post(path, json=cart)
    assert response.status_code == (201 if path == "/orders" else 200)
    assert response.json()["lines"][0]["quantity"] == 1000
