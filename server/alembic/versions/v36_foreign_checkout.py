"""V36 — the international-card one-time rail (Toss hosted window + confirm) beside the billing-key rail.

Additive. Two nullable columns on ``payments`` record which rail an attempt used and the kind of payment method (a
window payment has no saved method row to point at). Existing Toss attempts were all billing-key charges and are
labelled so. A unique index on the provider ``orderId`` makes "one attempt = one provider order" a database fact, so
no two attempt rows can ever name the same Toss payment.
"""

import sqlalchemy as sa

from alembic import op

revision = "v36fcheckout01"
down_revision = "v35krwprices01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("payments", sa.Column("rail", sa.String(16)))
    op.add_column("payments", sa.Column("method_kind", sa.String(24)))
    op.execute("UPDATE payments SET rail = 'BILLING_KEY' WHERE provider = 'toss' AND provider_order_id IS NOT NULL")
    op.execute("UPDATE payments SET method_kind = m.kind FROM student_payment_methods m "
               "WHERE payments.payment_method_id = m.id AND payments.method_kind IS NULL")
    op.create_index("uq_payments_provider_order_id", "payments", ["provider_order_id"], unique=True,
                    postgresql_where=sa.text("provider_order_id IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("uq_payments_provider_order_id", table_name="payments")
    op.drop_column("payments", "method_kind")
    op.drop_column("payments", "rail")
