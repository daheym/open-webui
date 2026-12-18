"""Let a chat owner protect a conversation from retention independently of pinning."""

import sqlalchemy as sa
from alembic import op

revision = 'fc3965e6eba7'
down_revision = '94904daed80b'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('chat', sa.Column('retention_protected', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column('chat', 'retention_protected')
