"""Stores orders and customer credit in a SQLite file (see config.orders_db)."""

import sqlite3
from contextlib import closing

from app import clock, config, pricing

MAX_CREDIT_CENTS = 2500


class CreditLimitExceeded(Exception):
    pass


def connect():
    connection = sqlite3.connect(config.orders_db())
    connection.row_factory = sqlite3.Row
    return connection


def init():
    """Create the tables if they are not there yet."""
    connection = connect()
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id       TEXT NOT NULL,
            request_id        TEXT NOT NULL,
            status            TEXT NOT NULL,      -- 'confirmed' or 'cancelled'
            provider_order_id TEXT NOT NULL,
            total             REAL NOT NULL,      -- what the order costs
            charged           REAL NOT NULL,      -- what the customer has paid for it
            created_at        TEXT NOT NULL       -- 2026-11-03T14:02:11Z
        );
        CREATE TABLE IF NOT EXISTS order_lines (
            order_id   INTEGER NOT NULL REFERENCES orders (id),
            sku        TEXT NOT NULL,
            quantity   INTEGER NOT NULL,
            unit_price REAL NOT NULL,
            line_total REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS credits (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id TEXT NOT NULL,
            amount      REAL NOT NULL,
            note        TEXT NOT NULL,
            created_at  TEXT NOT NULL
        );
        """
    )
    # Order numbers start at 1001.
    connection.execute(
        "INSERT INTO sqlite_sequence (name, seq)"
        " SELECT 'orders', 1000 WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = 'orders')"
    )
    connection.commit()
    connection.close()


# --- Orders ----------------------------------------------------------------------

def save_order(
    customer_id: str, request_id: str, provider_order_id: str,
    lines: list[dict], total: float, charged: float,
) -> tuple[int, bool]:
    """Check and insert in one transaction after the provider has accepted the purchase."""
    with closing(connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = _find_order(connection, customer_id, request_id)
        if existing is not None:
            return existing["id"], False
        cursor = connection.execute(
            "INSERT INTO orders (customer_id, request_id, status, provider_order_id, total, charged, created_at)"
            " VALUES (?, ?, 'confirmed', ?, ?, ?, ?)",
            (customer_id, request_id, provider_order_id, total, charged, clock.timestamp()),
        )
        order_id = cursor.lastrowid
        _insert_lines(connection, order_id, lines)
    return order_id, True


def _insert_lines(connection: sqlite3.Connection, order_id: int, lines: list[dict]) -> None:
    connection.executemany(
        "INSERT INTO order_lines (order_id, sku, quantity, unit_price, line_total) VALUES (?, ?, ?, ?, ?)",
        [
            (order_id, line["sku"], line["quantity"], line["unit_price"], line["line_total"])
            for line in lines
        ],
    )


def get_order(order_id):
    """The order with this id, or None."""
    connection = connect()
    row = connection.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    order = to_order(connection, row)
    connection.close()
    return order


def _find_order(
    connection: sqlite3.Connection, customer_id: str, request_id: str,
) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM orders WHERE customer_id = ? AND request_id = ? ORDER BY id LIMIT 1",
        (customer_id, request_id),
    ).fetchone()


def find_order(customer_id: str, request_id: str) -> dict | None:
    """The order this customer already made with this request_id, or None."""
    with closing(connect()) as connection:
        return to_order(connection, _find_order(connection, customer_id, request_id))


def orders_of_customer(customer_id):
    """All of a customer's orders, oldest first."""
    connection = connect()
    rows = connection.execute(
        "SELECT * FROM orders WHERE customer_id = ? ORDER BY id", (customer_id,)
    ).fetchall()
    orders = [to_order(connection, row) for row in rows]
    connection.close()
    return orders


def orders_on(date):
    """Confirmed orders placed on a date (text like 2026-11-03), oldest first."""
    connection = connect()
    rows = connection.execute(
        "SELECT * FROM orders WHERE status = 'confirmed' AND substr(created_at, 1, 10) = ? ORDER BY id",
        (date,),
    ).fetchall()
    orders = [to_order(connection, row) for row in rows]
    connection.close()
    return orders


def mark_cancelled(order_id):
    """The order is cancelled and the customer has their money back."""
    connection = connect()
    connection.execute("UPDATE orders SET status = 'cancelled', charged = 0 WHERE id = ?", (order_id,))
    connection.commit()
    connection.close()


def orders_for_repair() -> list[dict]:
    """Read order headers and lines in bulk for reconciliation."""
    with closing(connect()) as connection:
        headers = connection.execute("SELECT * FROM orders ORDER BY id").fetchall()
        lines = connection.execute("SELECT * FROM order_lines ORDER BY rowid").fetchall()
    lines_by_order: dict[int, list[dict]] = {row["id"]: [] for row in headers}
    for line in lines:
        item = dict(line)
        lines_by_order[item.pop("order_id")].append(item)
    orders = []
    for header in headers:
        order = dict(header)
        order_id = order.pop("id")
        orders.append({**order, "order_id": order_id, "lines": lines_by_order[order_id]})
    return orders


def update_repaired_order(
    order_id: int, status: str, total: float, charged: float, lines: list[dict] | None,
) -> None:
    """Persist the reconciled status, charge, and any changed lines together."""
    with closing(connect()) as connection, connection:
        connection.execute(
            "UPDATE orders SET status = ?, total = ?, charged = ? WHERE id = ?",
            (status, total, charged, order_id),
        )
        if lines is not None:
            connection.execute("DELETE FROM order_lines WHERE order_id = ?", (order_id,))
            _insert_lines(connection, order_id, lines)


def to_order(connection, row):
    if row is None:
        return None
    lines = connection.execute(
        "SELECT sku, quantity, unit_price, line_total FROM order_lines WHERE order_id = ? ORDER BY rowid",
        (row["id"],),
    ).fetchall()
    return {
        "order_id": row["id"],
        "customer_id": row["customer_id"],
        "request_id": row["request_id"],
        "status": row["status"],
        "provider_order_id": row["provider_order_id"],
        "created_at": row["created_at"],
        "lines": [dict(line) for line in lines],
        "total": row["total"],
        "charged": row["charged"],
    }


# --- Customer credit ---------------------------------------------------------------

def add_credit(customer_id: str, amount_cents: int, note: str) -> float:
    """Check the credit cap and update the balance as one write transaction."""
    with closing(connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        balance = _credit_cents(connection, customer_id) + amount_cents
        if balance > MAX_CREDIT_CENTS:
            raise CreditLimitExceeded()
        connection.execute(
            "INSERT INTO credits (customer_id, amount, note, created_at) VALUES (?, ?, ?, ?)",
            (customer_id, amount_cents / 100, note, clock.timestamp()),
        )
    return balance / 100


def _credit_cents(connection: sqlite3.Connection, customer_id: str) -> int:
    row = connection.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM credits WHERE customer_id = ?", (customer_id,)
    ).fetchone()
    return pricing.to_cents(row[0])


def credit_balance(customer_id: str) -> float:
    with closing(connect()) as connection:
        return _credit_cents(connection, customer_id) / 100


def cap_existing_credits() -> list[tuple[str, int]]:
    """Append one adjustment for each balance above the cap."""
    corrections = []
    with closing(connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        balances = connection.execute(
            "SELECT customer_id, SUM(amount) AS balance FROM credits GROUP BY customer_id ORDER BY customer_id"
        ).fetchall()
        for row in balances:
            excess = pricing.to_cents(row["balance"]) - MAX_CREDIT_CENTS
            if excess > 0:
                corrections.append((row["customer_id"], -excess))
        connection.executemany(
            "INSERT INTO credits (customer_id, amount, note, created_at) VALUES (?, ?, ?, ?)",
            [
                (customer_id, cents / 100, "Historical repair: balance capped at 25.00", clock.timestamp())
                for customer_id, cents in corrections
            ],
        )
    return corrections
