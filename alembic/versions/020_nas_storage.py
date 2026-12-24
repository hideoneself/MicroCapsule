"""Add per-application NAS storage configuration."""

from alembic import op
import sqlalchemy as sa

revision = '020'
down_revision = '019'


def upgrade():
    op.create_table(
        'nas_storage',
        sa.Column('key', sa.String(length=32), primary_key=True),
        sa.Column('app_id', sa.String(length=128), sa.ForeignKey('micro_apps.app_id', ondelete='RESTRICT'),
                  nullable=False, unique=True),
        sa.Column('host', sa.String(length=15), nullable=False),
        sa.Column('protocol', sa.String(length=4), nullable=False),
        sa.Column('share', sa.Text(), nullable=False),
        sa.Column('username', sa.Text(), nullable=False),
        sa.Column('secret', sa.Text(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('readonly', sa.Boolean(), nullable=False),
        sa.CheckConstraint("protocol IN ('smb', 'nfs')", name='ck_nas_storage_protocol'),
    )


def downgrade():
    op.drop_table('nas_storage')
