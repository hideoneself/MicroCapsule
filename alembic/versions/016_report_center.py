from alembic import op
import sqlalchemy as sa
revision = '016'
down_revision = '015'


def upgrade():
    op.create_table('report_grants', sa.Column('id', sa.Integer, primary_key=True), sa.Column('app_id', sa.String(128), sa.ForeignKey('micro_apps.app_id', ondelete='CASCADE'), nullable=False), sa.Column('user_id', sa.Integer, sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False), sa.Column('can_generate', sa.Boolean, nullable=False), sa.Column('can_download', sa.Boolean, nullable=False), sa.UniqueConstraint('app_id', 'user_id'))
    op.create_index('ix_report_grants_app_id', 'report_grants', ['app_id'])
    op.create_index('ix_report_grants_user_id', 'report_grants', ['user_id'])
    op.create_table('report_files', sa.Column('id', sa.Integer, primary_key=True), sa.Column('app_id', sa.String(128), sa.ForeignKey('micro_apps.app_id', ondelete='CASCADE'), nullable=False), sa.Column('user_id', sa.Integer, sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False), sa.Column('title', sa.String(128), nullable=False), sa.Column('filename', sa.String(180), nullable=False), sa.Column('status', sa.String(16), nullable=False), sa.Column('created_at', sa.DateTime, nullable=False), sa.Column('completed_at', sa.DateTime))
    op.create_index('ix_report_files_app_id', 'report_files', ['app_id'])
    op.create_index('ix_report_files_user_id', 'report_files', ['user_id'])


def downgrade():
    op.drop_table('report_files')
    op.drop_table('report_grants')
