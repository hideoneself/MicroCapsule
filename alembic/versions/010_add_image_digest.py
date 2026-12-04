"""Persist the verified OCI config/image digest; existing apps need preparation."""
from alembic import op
import sqlalchemy as sa

revision = '010'
down_revision = '009'


def upgrade():
    op.add_column('micro_apps', sa.Column('image_digest', sa.String(71),
                                        nullable=False, server_default=''))


def downgrade():
    op.drop_column('micro_apps', 'image_digest')
