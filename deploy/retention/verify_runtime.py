"""Fail the serving image build if an excluded native dependency returns."""

import os
from pathlib import Path


def check_libraries(roots):
    # Include versioned sonames and auditwheel's libname-<hash>.so form.
    excluded = ('libmbedtls', 'libmbedcrypto', 'libmbedx509', 'librist')
    for root in roots:
        for directory, _, filenames in os.walk(root):
            for name in filenames:
                if name.startswith(excluded) and '.so' in name:
                    raise RuntimeError(f'Unexpected runtime library {Path(directory) / name}')


if __name__ == '__main__':
    check_libraries(['/usr', '/opt', '/app'])
