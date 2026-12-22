"""Fail the serving image build if an excluded native dependency returns."""

import hashlib
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
from pathlib import Path


def check_libraries(roots):
    # Include versioned sonames and auditwheel's libname-<hash>.so form.
    excluded = ('libmbedtls', 'libmbedcrypto', 'libmbedx509', 'librist', 'libxml2')
    media = ('libavcodec', 'libavdevice', 'libavfilter', 'libavformat', 'libavutil', 'libswresample', 'libswscale')
    for root in roots:
        for directory, _, filenames in os.walk(root):
            for name in filenames:
                if '.so' not in name:
                    continue
                if name.startswith(excluded) or (name.startswith(media) and directory != '/usr/local/lib'):
                    raise RuntimeError(f'Unexpected runtime library {Path(directory) / name}')


def check_media():
    import av
    import cv2

    # The wheel versions alone do not identify their bundled FFmpeg builds.
    if av.ffmpeg_version_info != '8.1.4':
        raise RuntimeError(f'Review the FFmpeg version used by PyAV: {av.ffmpeg_version_info}')
    for tool in ('ffmpeg', 'ffprobe'):
        version = subprocess.check_output([tool, '-version'], text=True).splitlines()[0]
        if not version.startswith(f'{tool} version {av.ffmpeg_version_info} '):
            raise RuntimeError(f'Unexpected media tool: {version}')
    if hasattr(cv2, 'VideoCapture') or not hasattr(cv2, 'imdecode'):
        raise RuntimeError('Expected OpenCV image codecs without video support')


def check_chroma():
    import chromadb_rust_bindings as native

    if importlib.util.find_spec('chromadb') or shutil.which('chroma') or hasattr(native, 'cli'):
        raise RuntimeError('Unexpected Chroma SDK, server or CLI')
    parameters = inspect.signature(native.Bindings.create_collection).parameters
    if set(parameters) != {'self', 'name', 'metadata', 'get_or_create', 'tenant', 'database'}:
        raise RuntimeError('Review the embedded collection creation API')
    if hasattr(native.Bindings, 'update_collection') or hasattr(native.Bindings, 'get_collection_by_id'):
        raise RuntimeError('Unexpected Chroma collection configuration API')
    inventory = json.loads(Path('/usr/local/share/doc/chroma/chroma.cdx.json').read_text())
    digest = hashlib.sha256(Path(native.__file__).read_bytes()).hexdigest()
    if inventory['metadata']['component']['hashes'] != [{'alg': 'SHA-256', 'content': digest}]:
        raise RuntimeError('Chroma inventory does not match the installed binary')


if __name__ == '__main__':
    if importlib.util.find_spec('orjson') is not None:
        raise RuntimeError('Unexpected orjson in the serving image (CVE-2026-120506)')
    check_libraries(['/usr', '/opt', '/app'])
    check_media()
    check_chroma()
    # lxml and xmlsec link their own XML parsers. Neither needs Debian libxml2.
    from lxml import etree
    import xmlsec

    for version in (etree.LIBXML_VERSION, xmlsec.get_libxml_version()):
        if version < (2, 11, 0):
            raise RuntimeError(f'Review bundled libxml2 {version} for CVE-2026-6653')
