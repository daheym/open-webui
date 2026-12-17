"""Join the official v0.14.1 and retention histories.

The two branches create independent schema objects. Keeping both parents
allows upgrades from an official install or the original retention preview.
"""

revision = 'ce255f3d9fbf'
down_revision = ('7d2f4b9c1e60', 'ea4b7f019d32')
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
