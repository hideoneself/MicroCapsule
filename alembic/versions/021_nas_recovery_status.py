"""Persist NAS recovery status without storing credentials in diagnostics."""

from alembic import op
import sqlalchemy as sa

revision = '021'
down_revision = '020'


def upgrade():
    with op.batch_alter_table('nas_storage') as batch:
        batch.add_column(sa.Column('last_error', sa.Text(), nullable=False, server_default=''))
        batch.add_column(sa.Column('last_checked_at', sa.DateTime(), nullable=True))
        batch.add_column(sa.Column('last_recovered_at', sa.DateTime(), nullable=True))


def downgrade():
    with op.batch_alter_table('nas_storage') as batch:
        batch.drop_column('last_recovered_at')
        batch.drop_column('last_checked_at')
        batch.drop_column('last_error')
