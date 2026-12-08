"""Store AI report drafts by scope and allow confirmations without a Scanner signal."""

import sqlalchemy as sa
from alembic import op

revision = "2f54d1a47c9e"
down_revision = "b8c4a761de39"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("strategies") as table:
        table.add_column(sa.Column("report_proposal_key", sa.String(60)))
        table.create_unique_constraint("uq_strategy_report_proposal", ["report_proposal_key"])
    with op.batch_alter_table("confirmed_strategy_revisions") as table:
        table.alter_column("source_scan_result_id", existing_type=sa.Integer(), nullable=True)


def downgrade():
    # A safe downgrade requires resolving any confirmed standalone drafts first.
    with op.batch_alter_table("confirmed_strategy_revisions") as table:
        table.alter_column("source_scan_result_id", existing_type=sa.Integer(), nullable=False)
    with op.batch_alter_table("strategies") as table:
        table.drop_constraint("uq_strategy_report_proposal", type_="unique")
        table.drop_column("report_proposal_key")
