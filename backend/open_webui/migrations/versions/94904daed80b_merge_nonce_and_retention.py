"""Join the official v0.14.2 nonce table to the existing retention schema.

Both histories include v0.14.1. The nonce and retention migrations create
independent objects, so upgrading either branch only needs the missing parent.
"""

revision = '94904daed80b'
down_revision = ('a8c3e5f2d917', 'ce255f3d9fbf')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
