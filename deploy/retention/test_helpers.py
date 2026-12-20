"""Negative controls for release checks. No stack is started or changed."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from checks import check_chroma_scan, image_findings
from diagnostics import compare, parse
from release import HERE, RELEASE, latest_tag, matching_revision, migration_heads
from stack import LABEL, Stack, marker, private_network
from verify_runtime import check_libraries


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / 'component.ts').write_text('one\none\ntwo\n')
        self.report = (
            '1 START "/app"\n2 ERROR "component.ts" 1:3 "mismatch"\n'
            '3 COMPLETED 1 FILES 1 ERRORS 0 WARNINGS 1 FILES_WITH_PROBLEMS\n'
        )

    def test_line_shifts_only(self):
        baseline = parse(self.root, self.report, 1)
        compare(baseline, parse(self.root, self.report.replace('1:3', '2:3'), 1))
        with self.assertRaises(ValueError), redirect_stdout(io.StringIO()):
            compare(baseline, parse(self.root, self.report.replace('1:3', '3:3'), 1))

    def test_new_and_duplicate_errors_fail(self):
        original = parse(self.root, self.report, 1)
        for changed in (original + original, parse(self.root, self.report.replace('mismatch', 'regression'), 1)):
            with self.assertRaises(ValueError), redirect_stdout(io.StringIO()):
                compare(original, changed)

    def test_checker_crashes_and_incomplete_output_fail(self):
        for log, code in [
            ('', 0),
            (self.report, 137),
            (self.report, 0),
            (self.report.split('3 COMPLETED')[0], 1),
            (self.report.replace('1 ERRORS', '2 ERRORS'), 1),
            (self.report.replace('1 FILES ', '0 FILES '), 1),
        ]:
            with self.assertRaises(ValueError):
                parse(self.root, log, code)

    def test_scanner_matches_revision_and_includes_both_ecosystems(self):
        labels = {'org.opencontainers.image.revision': 'fork', 'retention.source': 'source'}
        report = {
            'Metadata': {'ImageConfig': {'config': {'Labels': labels}}},
            'Results': [{'Type': 'debian'}],
        }
        with self.assertRaises(RuntimeError):
            image_findings(report, 'fork', 'source')
        finding = {'Severity': 'CRITICAL', 'PkgName': 'example', 'InstalledVersion': '1', 'VulnerabilityID': 'CVE-test'}
        report['Results'].append({'Type': 'python-pkg', 'Vulnerabilities': [finding]})
        for revision, source in [('stale', 'source'), ('fork', 'different')]:
            with self.assertRaises(RuntimeError):
                image_findings(report, revision, source)
        self.assertEqual(image_findings(report, 'fork', 'source')[0][:3], ('CRITICAL', 'python-pkg', 'example'))

    def test_native_scan_requires_every_listed_crate_and_reports_critical(self):
        inventory = {'components': [{'name': name, 'version': '1'} for name in ('chromadb_rust_bindings', 'extra')]}
        cargo = {
            'Type': 'cargo',
            'Target': 'usr/local/share/doc/chroma/chroma.cdx.json',
            'Packages': [{'Name': 'chromadb_rust_bindings', 'Version': '1'}],
        }
        labels = {'org.opencontainers.image.revision': 'fork', 'retention.source': 'source'}
        report = {
            'Metadata': {'ImageConfig': {'config': {'Labels': labels}}},
            'Results': [{'Type': 'debian'}, {'Type': 'python-pkg'}, cargo],
        }
        with self.assertRaises(RuntimeError):
            check_chroma_scan(report, inventory)
        cargo['Packages'].append({'Name': 'extra', 'Version': '1'})
        cargo['Vulnerabilities'] = [
            {'Severity': 'CRITICAL', 'PkgName': 'extra', 'InstalledVersion': '1', 'VulnerabilityID': 'CVE-test'}
        ]
        check_chroma_scan(report, inventory)
        self.assertEqual(image_findings(report, 'fork', 'source')[0][:3], ('CRITICAL', 'cargo', 'extra'))
        for missing in ({'components': []}, {'components': [{'name': 'chromadb_rust_bindings', 'version': '2'}]}):
            with self.assertRaises(RuntimeError):
                check_chroma_scan(report, missing)


class Deployment(unittest.TestCase):
    def test_runtime_rejects_excluded_libraries_even_in_a_wheel(self):
        with tempfile.TemporaryDirectory() as root:
            libs = Path(root) / 'package.libs'
            libs.mkdir()
            (libs / 'libssl.so.3').touch()
            (libs / 'libavif-1234.so.16').touch()
            check_libraries([root])
            for name in (
                'libmbedtls.so.21',
                'libmbedcrypto-1234.so.16',
                'libmbedx509.so',
                'librist.so.4',
                'libxml2-1234.so.2',
                'libavformat-feae931d.so.62.12.103',
                'libavcodec.so.59',
            ):
                with self.subTest(name=name), self.assertRaises(RuntimeError):
                    (libs / name).touch()
                    check_libraries([root])
                (libs / name).unlink()

    def test_numeric_tag_order_and_exclusion_of_preview_builds(self):
        names = ['v0.9.9', 'v0.14.2', 'v0.14.11', 'v0.14.9', 'v1.0.0-rc.1', 'v0.15.0-dev', 'v0.16.0-slim']
        with patch('release.git', return_value='\n'.join(f'hash\trefs/tags/{name}' for name in names)):
            self.assertEqual(latest_tag(), 'v0.14.11')
        with patch('release.git', return_value='hash\trefs/tags/v2.0.0-rc.3'), self.assertRaises(RuntimeError):
            latest_tag()

    def test_one_migration_head(self):
        self.assertEqual(migration_heads(), {RELEASE['FORK_HEAD']})
        self.assertEqual(migration_heads(RELEASE['UPSTREAM_COMMIT']), {RELEASE['UPSTREAM_HEAD']})

    def test_smoke_checks_the_running_fork_schema(self):
        stack = Stack('unused')
        for base, head in [
            ('UPSTREAM_COMMIT', 'FORK_HEAD'),
            ('PREVIOUS_COMMIT', 'PREVIOUS_FORK_HEAD'),
        ]:
            with patch.object(stack, 'running_base', return_value=RELEASE[base]), patch.object(stack, 'script') as run:
                stack.smoke('')
                run.assert_called_once_with('smoke.py', '', expected_head=RELEASE[head])
        with patch.object(stack, 'running_base', return_value=None), self.assertRaises(RuntimeError):
            stack.smoke('')

    def test_application_pin_requires_the_same_build_inputs(self):
        revision = 'a' * 40
        with patch('release.git', return_value=revision), patch('release.fingerprint') as fingerprint:
            fingerprint.return_value = 'same'
            self.assertEqual(matching_revision('HEAD', revision), revision)
            for invalid in ('HEAD', revision[:12], 'b' * 40):
                with self.assertRaises(RuntimeError):
                    matching_revision('HEAD', invalid)
            fingerprint.side_effect = ['old', 'new']
            with self.assertRaisesRegex(RuntimeError, 'inputs differ'):
                matching_revision('HEAD', revision)

    def test_release_preview_detects_diverging_migrations(self):
        from manage import preview_merge

        revisions = [
            b"revision = 'base'\ndown_revision = None",
            b"revision = 'retention'\ndown_revision = 'base'",
            b"revision = 'official'\ndown_revision = 'base'",
        ]
        with (
            patch('manage.latest_tag', return_value=RELEASE['UPSTREAM_TAG']),
            patch('manage.fetch_tag', return_value=RELEASE['UPSTREAM_COMMIT']),
            patch('release.migration_sources', return_value=revisions),
            redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(RuntimeError, 'merge migration'),
        ):
            preview_merge()

    def test_unknown_volume_and_repeat_initialization_are_refused(self):
        volume = 'synthetic'
        with patch('stack.inspect', return_value={'Labels': {}}), self.assertRaises(RuntimeError):
            marker(volume)
        labels = {LABEL: volume, 'retention.fixture': '0' * 32}
        with patch('stack.inspect', return_value={'Labels': labels}), self.assertRaises(RuntimeError):
            from stack import create_volume

            create_volume(volume)

    def test_lan_requires_an_explicit_private_subnet(self):
        for ip, subnet in [('0.0.0.0', '0.0.0.0/0'), ('192.0.2.1', '192.0.2.0/24'), ('10.0.1.1', '10.0.2.0/24')]:
            with self.assertRaises((ValueError, RuntimeError)):
                private_network(ip, subnet)

    def test_loopback_and_lan_compose(self):
        with patch.dict(os.environ, FORK_LAN_IP='10.1.2.3', FORK_LAN_CIDR='10.1.2.0/24', FORK_PORT='3001'):
            for lan in (False, True):
                stack = Stack('local:test', lan=lan)
                config = json.loads(stack.compose('config', '--format', 'json', capture=True))
                services = config['services']
                ports = services['loopback']['ports']
                self.assertEqual({p['host_ip'] for p in ports}, {'127.0.0.1', '10.1.2.3'} if lan else {'127.0.0.1'})
                self.assertTrue(config['networks']['default']['internal'])
                self.assertEqual(config['volumes']['data']['name'], stack.volume)
                self.assertEqual(services['webui']['environment']['DATA_RETENTION_FORCE_DRY_RUN'], 'true')
                self.assertEqual(services['webui']['environment']['ENABLE_CONTEXT_COMPACTION'], 'true')
                self.assertEqual(services['webui']['environment']['CONTEXT_COMPACTION_MANUAL_ONLY'], 'true')
                allowed = {'http://127.0.0.1:3001', 'http://127.0.0.1:5173'}
                if lan:
                    allowed.add('http://10.1.2.3:3001')
                self.assertEqual(services['webui']['environment']['WEBUI_URL'], '')
                self.assertEqual(set(services['webui']['environment']['CORS_ALLOW_ORIGIN'].split(';')), allowed)
                for name in ('webui', 'fixture'):
                    self.assertNotIn('ports', services[name])
                    self.assertEqual(list(services[name]['networks']), ['default'])

    def test_model_proxy_keeps_the_webui_internal_and_credentials_out_of_compose(self):
        with tempfile.TemporaryDirectory() as temp:
            key = Path(temp) / 'key'
            key.write_text('fixture-key-for-config-test')
            key.chmod(0o600)
            settings = {
                'FORK_MODEL_NETWORK': 'test-network',
                'FORK_MODEL_TARGET': 'test-model:8000',
                'FORK_MODEL_KEY_FILE': str(key),
                'FORK_LAN_IP': '10.1.2.3',
                'FORK_LAN_CIDR': '10.1.2.0/24',
                'FORK_PORT': '3001',
            }
            with patch.dict(os.environ, settings), patch('stack.inspect', return_value={'Name': 'test-network'}):
                for lan in (False, True):
                    stack = Stack('local:test', lan=lan, model=True)
                    raw = stack.compose('config', '--format', 'json', capture=True)
                    self.assertNotIn(key.read_bytes(), raw)
                    config = json.loads(raw)
                    services = config['services']
                    webui = services['webui']
                    proxy = services['fixture']
                    self.assertEqual(list(webui['networks']), ['default'])
                    self.assertTrue(config['networks']['default']['internal'])
                    self.assertEqual(webui['environment']['ENABLE_PERSISTENT_CONFIG'], 'false')
                    self.assertEqual(webui['environment']['RETENTION_EXTERNAL_MODEL'], 'true')
                    self.assertEqual(webui['environment']['ENABLE_CONTEXT_COMPACTION'], 'true')
                    self.assertEqual(webui['environment']['CONTEXT_COMPACTION_MANUAL_ONLY'], 'true')
                    self.assertEqual(webui['environment']['DATA_RETENTION_FORCE_DRY_RUN'], 'true')
                    self.assertNotIn('secrets', webui)
                    self.assertNotIn('ports', webui)
                    self.assertNotIn('ports', proxy)
                    self.assertEqual(proxy['secrets'][0]['source'], 'model_key')
                    self.assertEqual(config['secrets']['model_key']['file'], str(key))
                    self.assertEqual(set(proxy['networks']), {'default', 'inference'})
                    self.assertEqual(proxy['networks']['default']['interface_name'], 'trial0')
                    self.assertEqual(config['networks']['inference']['name'], 'test-network')
                    bindings = {p['host_ip'] for p in services['loopback']['ports']}
                    self.assertEqual(bindings, {'127.0.0.1', '10.1.2.3'} if lan else {'127.0.0.1'})
                    if lan:
                        self.assertEqual(services['loopback']['environment']['ALLOWED_NETWORK'], '10.1.2.0/24')
                        self.assertIn('http://10.1.2.3:3001', webui['environment']['CORS_ALLOW_ORIGIN'])
                with self.assertRaises(RuntimeError):
                    Stack('local:test', disposable=True, model=True)
                for network in ('bridge', 'host', 'none', stack.name + '_local', stack.name + '_default'):
                    with patch.dict(os.environ, FORK_MODEL_NETWORK=network), self.assertRaises(RuntimeError):
                        Stack('local:test', lan=True, model=True)
                key.chmod(0o644)
                with self.assertRaises(RuntimeError):
                    Stack('local:test', model=True)

    def test_host_override_requires_an_image_and_preserves_service_settings(self):
        base = b"""services:
  open-webui:
    image: example:old
    depends_on: [inference]
    ports: ['3000:8080']
    volumes: ['example-data:/app/backend/data']
    environment:
      OPENAI_API_BASE_URL: http://inference:8000/v1
  inference:
    image: example:model
volumes:
  example-data: {}
"""
        args = [
            'docker',
            'compose',
            '--env-file',
            '/dev/null',
            '-p',
            'verify-config',
            '-f',
            '-',
            '-f',
            HERE / 'compose.host.yaml',
            'config',
            '--format',
            'json',
        ]
        env = {k: v for k, v in os.environ.items() if not k.startswith(('COMPOSE_', 'FORK_'))}
        missing = subprocess.run(args, input=base, capture_output=True, env=env)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn(b'FORK_IMAGE', missing.stderr)
        env['FORK_IMAGE'] = 'example:tested'
        config = json.loads(subprocess.check_output(args, input=base, env=env))
        service = config['services']['open-webui']
        self.assertEqual(service['image'], 'example:tested')
        self.assertEqual(service['pull_policy'], 'never')
        self.assertEqual(service['environment']['DATA_RETENTION_FORCE_DRY_RUN'], 'true')
        self.assertEqual(service['environment']['OPENAI_API_BASE_URL'], 'http://inference:8000/v1')
        self.assertIn('inference', service['depends_on'])
        self.assertEqual(service['ports'][0]['published'], '3000')
        self.assertEqual(service['volumes'][0]['target'], '/app/backend/data')


if __name__ == '__main__':
    unittest.main()
