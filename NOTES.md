# Order service repair

## Service changes

- A purchase starts with a stable provider reference derived from the customer and request ID. The service looks up that reference after a timeout because the provider can time out after billing. It checks recovered orders against the expected customer, cart, amount, and status. A replay compares the cart after combining quantities and ignoring line order. A purchase lock and a SQLite write transaction make concurrent identical requests reuse one local order.
- If SQLite reports a save error after provider payment, the service checks whether the matching order committed. When the row is absent, it cancels and refunds the provider order before returning 503, so the refund does not depend on a customer retry. After a full refund, a retry with the same cart can use the next deterministic reference. If the save outcome or refund cannot be verified, the service records the provider order ID for reconciliation.
- A stock refusal releases any partial hold before the service returns 409. The provider client shares a cooldown across requests in the service process because calling during a rate limit can extend it. Long waits return 503 with a rounded-up `Retry-After` header.
- Prices and discounts are calculated in whole cents. Percentage discounts round on each unit, and the cheapest mug units receive every free unit the cart earns. The provider receives the total in cents, and SQLite records the payment amount confirmed by the provider.
- Cancellation updates the local order after the provider confirms cancellation and the refund. The daily report counts confirmed sales. Credit additions check the 25.00 cap in the same SQLite transaction that records the credit.

## Historical settlement

Run `uv run python -m app.repair` with the service stopped. The command uses the configured database, provider state, and service log paths. Test runs used disposable copies of the exercise snapshot.

The repair keeps the oldest local order for each purchase and verifies its provider link, customer, and items. A cancellation on that row remains authoritative even if a later duplicate is confirmed. A cancelled newer duplicate leaves an older confirmed order in place when its provider order is still live. The repair cancels and refunds duplicate or unlinked provider orders, releases leftover holds, and preserves local order history.

`AI-LOG/` is eligible for Git tracking so the candidate can add the manually exported conversation required for submission.

The repair reprices historical lines with the service's pricing rules. Refunds are processed before increases. It collects a shortfall only for a retained, confirmed local order that matches a live provider order. Payment updates set an absolute amount. If interrupted after a payment adjustment but before SQLite is updated, the next run reads the provider amount and resumes the local update. Excess historical shop credit is corrected by an appended ledger entry with a reason. The repair records each completed provider adjustment and credit correction in the service log.

## Verification

- Baseline on Python 3.12.10 after `uv sync --locked` via `python -m uv`: **27 passed**.
- Final suite: **50 passed**, including a refund after a failed save without a customer retry, a save error after SQLite committed, a failed refund completed by repair, and mixed historical order statuses in both directions.
- The supplied snapshot needed 57 cancellations or refunds, 237 live amount adjustments, 22 hold releases, 209 local order updates, and two credit adjustments. A second run reported zero changes. The SQLite, provider state, and log files were byte-for-byte identical after that run.
- Uvicorn started against both an empty database and the repaired snapshot. The repaired 3 November report returned **71 orders and 1,428.03 in revenue**.

## Remaining concerns

- The repair assumes the provider snapshot belongs to this shop and that the service and other operators are idle during the repair. A missing or conflicting provider link stops reconciliation before payments are changed and requires reviewing that record.
- SQLite and the provider commit independently. A process interruption, an unreadable SQLite database, or a failed provider refund can leave a charge to be resolved by running the repair with the service stopped. If both a create reply and the provider lookup are unavailable, the client may see 503 until a later retry can establish the outcome.
- The cooldown and purchase lock apply within one service process. A multi-worker deployment would need shared coordination for cooldowns and refunds after save errors.
