"""Export Cargo's selected target graph, including build dependencies, for Trivy."""

import hashlib
import json
import tomllib
from pathlib import Path

output = Path('/out')
binary = output / 'chromadb_rust_bindings.abi3.so'


def packages_in(path):
    entries = tomllib.loads(Path(path).read_text())['package']
    return {(p['name'], p['version']): p for p in entries}


upstream = packages_in('/tmp/upstream.lock')
packages = packages_in('Cargo.lock')
for key, package in packages.items():
    if any(package.get(field) != upstream[key].get(field) for field in ('source', 'checksum')):
        raise ValueError(f'Unexpected dependency change for {key}')

components = {}
# cargo tree --prefix none prints "name vversion [source] [(*)]".
# Use its resolved graph, not the unrelated services in the workspace lock.
for line in Path('/tmp/crates').read_text().splitlines():
    name, version, *_ = line.split()
    version = version.removeprefix('v')
    package = packages[name, version]
    ref = f'pkg:cargo/{name}@{version}'
    component = {'type': 'library', 'name': name, 'version': version, 'purl': ref, 'bom-ref': ref}
    if 'checksum' in package:
        component['hashes'] = [{'alg': 'SHA-256', 'content': package['checksum']}]
    if package.get('source', '').startswith('git+'):
        component['externalReferences'] = [{'type': 'vcs', 'url': package['source']}]
    components[ref] = component

names = {component['name'] for component in components.values()}
if not {'chromadb_rust_bindings', 'chroma-sqlite', 'hnswlib', 'pyo3'} <= names:
    raise ValueError('Incomplete Chroma graph')
if names & {'zip', 'zip-extract', 'chroma-cli', 'utoipa-swagger-ui'}:
    raise ValueError('Unexpected CLI, Swagger or archive extraction dependency')

inventory = {
    'bomFormat': 'CycloneDX',
    'specVersion': '1.5',
    'version': 1,
    'metadata': {
        'component': {
            'type': 'library',
            'name': binary.name,
            'version': '1.5.9-local',
            'hashes': [{'alg': 'SHA-256', 'content': hashlib.sha256(binary.read_bytes()).hexdigest()}],
        }
    },
    'components': list(components.values()),
}
(output / 'chroma.cdx.json').write_text(json.dumps(inventory, sort_keys=True) + '\n')
