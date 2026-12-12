"""DT input-side power/energy and modelled loss columns

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

COLS = ("p_input_kw", "energy_input_kwh", "loss_kw")


def upgrade() -> None:
    for c in COLS:
        op.execute(f"ALTER TABLE telemetry_history ADD COLUMN IF NOT EXISTS {c} double precision")


def downgrade() -> None:
    for c in COLS:
        op.drop_column("telemetry_history", c)
