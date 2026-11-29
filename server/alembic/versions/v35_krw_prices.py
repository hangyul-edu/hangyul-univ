"""V35 — the owner-approved domestic KRW price list, beside the international USD one.

Additive data only: one ``service_prices`` row per plan in KRW, where the plan exists and has none. No existing price,
order or snapshot is touched. The amounts are written here as they were approved on 2026-11-29 (a migration is
history); the live source is ``packages/types/src/plans.ts`` → ``shared/plans.json``.
"""

import uuid

import sqlalchemy as sa

from alembic import op

revision = "v35krwprices01"
down_revision = "v34catalog0001"
branch_labels = None
depends_on = None

KRW = {"BASIC": 239_000, "ALL_IN_ONE": 469_000, "PREMIUM": 799_000}


def upgrade() -> None:
    bind = op.get_bind()
    for code, amount in KRW.items():
        product_id = bind.execute(sa.text("SELECT id FROM service_products WHERE code = :c"), {"c": code}).scalar()
        if product_id is None:
            continue  # an empty database: the reference seed writes both lists
        exists = bind.execute(sa.text("SELECT 1 FROM service_prices WHERE product_id = :p AND currency = 'KRW' AND country_code IS NULL"),
                              {"p": product_id}).scalar()
        if exists:
            continue
        bind.execute(sa.text("INSERT INTO service_prices (id, product_id, currency, amount_minor, country_code, is_demo, created_at, updated_at) "
                             "VALUES (:id, :p, 'KRW', :a, NULL, false, now(), now())"),
                     {"id": uuid.uuid4(), "p": product_id, "a": amount})


def downgrade() -> None:
    # Orders keep their own currency and amount; ``orders.price_id`` is ON DELETE SET NULL.
    op.get_bind().execute(sa.text("DELETE FROM service_prices WHERE currency = 'KRW' AND country_code IS NULL "
                                  "AND product_id IN (SELECT id FROM service_products WHERE code IN ('BASIC','ALL_IN_ONE','PREMIUM'))"))
