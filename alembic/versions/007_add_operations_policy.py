"""Persist Python service/task and operations policy."""
from alembic import op
import sqlalchemy as sa
revision = "007"
down_revision = "006"

def upgrade():
    for name, kind, default in [
        ('execution_mode',sa.String(16),'service'), ('health_path',sa.String(256),''),
        ('network_mode',sa.String(16),'shared'), ('last_error',sa.Text(),''),
        ('restart_limit',sa.Integer(), '0'), ('restart_count',sa.Integer(),'0'),
        ('max_disk_mb',sa.Integer(),'1024')]:
        op.add_column('micro_apps', sa.Column(name, kind, nullable=False, server_default=default))

def downgrade():
    for name in ['execution_mode','health_path','network_mode','last_error','restart_limit','restart_count','max_disk_mb']:
        op.drop_column('micro_apps',name)
