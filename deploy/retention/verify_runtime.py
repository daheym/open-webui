"""Fail the serving image build if an excluded native dependency returns."""

import os
from pathlib import Path


def check_libraries(roots):
    # Include versioned sonames and auditwheel's libname-<hash>.so form.
    excluded = ('libmbedtls', 'libmbedcrypto', 'libmbedx509', 'librist', 'libxml2')
    for root in roots:
        for directory, _, filenames in os.walk(root):
            for name in filenames:
                if name.startswith(excluded) and '.so' in name:
                    raise RuntimeError(f'Unexpected runtime library {Path(directory) / name}')


if __name__ == '__main__':
    check_libraries(['/usr', '/opt', '/app'])
    # lxml and xmlsec link their own XML parsers. Neither needs Debian libxml2.
    from lxml import etree
    import xmlsec

    for version in (etree.LIBXML_VERSION, xmlsec.get_libxml_version()):
        if version < (2, 11, 0):
            raise RuntimeError(f'Review bundled libxml2 {version} for CVE-2026-6653')
