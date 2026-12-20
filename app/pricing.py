"""Price carts in whole cents, exposing numeric amounts in currency units."""

from decimal import Decimal, ROUND_HALF_UP

from app.catalog import DEALS, PRODUCTS, find_deal


def to_cents(amount: float | Decimal) -> int:
    return int((Decimal(str(amount)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def price_cart(items: list[dict]) -> dict:
    """Return one priced line per product in the cart."""
    lines = []
    for sku, quantity in merge_quantities(items).items():
        unit_cents = to_cents(PRODUCTS[sku]["price"])
        deal = find_deal(sku)
        line_cents = unit_cents * quantity
        if deal is not None and deal["type"] == "percent_off":
            discounted = (unit_cents * (100 - deal["percent"]) + 50) // 100
            line_cents = discounted * quantity
        elif deal is not None and deal["type"] == "multi_buy":
            sets, remaining = divmod(quantity, deal["quantity"])
            line_cents = sets * to_cents(deal["price"]) + remaining * unit_cents
        lines.append({
            "sku": sku,
            "quantity": quantity,
            "unit_price": unit_cents,
            "line_total": line_cents,
        })

    for deal in DEALS:
        if deal["type"] == "buy_get_free":
            apply_buy_get_free(lines, deal)

    return {
        "lines": [
            {**line, "unit_price": line["unit_price"] / 100, "line_total": line["line_total"] / 100}
            for line in lines
        ],
        "total": sum(line["line_total"] for line in lines) / 100,
    }


def merge_quantities(items: list[dict]) -> dict[str, int]:
    """Add up the quantity per product, preserving the first occurrence."""
    quantities = {}
    for item in items:
        quantities[item["sku"]] = quantities.get(item["sku"], 0) + item["quantity"]
    return quantities


def apply_buy_get_free(lines: list[dict], deal: dict) -> None:
    """Deduct all free units from the cheapest qualifying products first."""
    in_deal = [line for line in lines if line["sku"] in deal["skus"]]
    units = sum(line["quantity"] for line in in_deal)
    free_units = units // (deal["buy"] + deal["free"]) * deal["free"]
    for line in sorted(in_deal, key=lambda line: line["unit_price"]):
        if free_units == 0:
            break
        free_on_line = min(free_units, line["quantity"])
        line["line_total"] -= line["unit_price"] * free_on_line
        free_units -= free_on_line
