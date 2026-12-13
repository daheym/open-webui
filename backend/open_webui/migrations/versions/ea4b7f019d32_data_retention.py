"""Retention policy, audit history and transactional outbox."""

import sqlalchemy as sa
from alembic import op

revision = 'ea4b7f019d32'
down_revision = '3b7e1c9a5f20'
branch_labels = None
depends_on = None


def upgrade():
    state = op.create_table(
        'retention_state',
        sa.Column('id', sa.Integer, primary_key=True),
        sa.Column('policy', sa.JSON),
        sa.Column('next_run', sa.BigInteger),
        sa.Column('active', sa.String(36)),
        sa.Column('heartbeat', sa.BigInteger),
        sa.Column('last_attempt', sa.BigInteger),
        sa.Column('last_success', sa.BigInteger),
    )
    op.bulk_insert(state, [{'id': 1}])
    op.create_table(
        'retention_job',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('mode', sa.String(16), nullable=False),
        sa.Column('actor', sa.Text, nullable=False),
        sa.Column('status', sa.String(32), nullable=False),
        sa.Column('started', sa.BigInteger, nullable=False),
        sa.Column('finished', sa.BigInteger),
        sa.Column('policy', sa.JSON, nullable=False),
        sa.Column('report', sa.JSON, nullable=False),
    )
    op.create_index('ix_retention_job_started', 'retention_job', ['started'])
    op.create_table(
        'retention_file',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('owner', sa.Text, nullable=False),
        sa.Column('path', sa.Text, nullable=False),
        sa.Column('updated', sa.BigInteger, nullable=False),
        sa.Column('indexed', sa.Integer, nullable=False),
        sa.Column('stage', sa.String(16), nullable=False),
        sa.Column('attempts', sa.Integer, nullable=False),
        sa.Column('retry_at', sa.BigInteger, nullable=False),
        sa.Column('error', sa.String(40)),
    )
    op.create_index('ix_retention_file_retry_at', 'retention_file', ['retry_at'])
    op.create_index('ix_chat_file_retention_file', 'chat_file', ['file_id', 'chat_id'])


def downgrade():
    op.drop_index('ix_chat_file_retention_file', table_name='chat_file')
    for table in ('retention_file', 'retention_job', 'retention_state'):
        op.drop_table(table)
