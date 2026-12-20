#!/usr/bin/env python3
"""Verify the Agy candidate lifecycle with disposable homes and the packaged public Skill."""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import build_local
import install

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import package_skill


class InstallTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.storage = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.storage.cleanup)
        cls.base = Path(cls.storage.name).resolve()
        cls.bundles = []
        for index in range(2):
            version = f'0.90.{index}'
            skill = package_skill.build_package(cls.base, candidate_version='v' + version)
            bundle = build_local.build(cls.base, skill, version)
            extracted = cls.base / version
            with ZipFile(bundle) as zipped:
                zipped.extractall(extracted)
            cls.bundles.append(extracted)

    def setUp(self):
        working = tempfile.TemporaryDirectory()
        self.addCleanup(working.cleanup)
        self.home = Path(working.name).resolve() / 'user with space'
        self.home.mkdir()
        self.binary = os.environ.get('WORKLOG_TEST_AGY')
        if not self.binary:
            def fake(binary, args, home, **kwargs):
                plugin = home / '.gemini/config/plugins' / install.PLUGIN
                if args[0] == 'install':
                    shutil.copytree(args[1], plugin)
                elif args[0] == 'uninstall':
                    shutil.rmtree(plugin)
                elif args[0] == 'list':
                    manifest = install.read_json(plugin / 'plugin.json') if plugin.exists() else None
                    return json.dumps([dict(manifest, path=str(plugin), enabled=True, source='antigravity')] if manifest else [])
                return ''
            mocked_host = patch.object(install, 'run_agy', side_effect=fake)
            mocked_host.start()
            self.addCleanup(mocked_host.stop)
            self.binary = 'simulated-cli'
        self.skill, self.plugin, self.state = install.paths_for(self.home)

    def manage(self, operation='install', index=0):
        return install.manage(operation, self.home, self.binary, self.bundles[index])

    def test_install_upgrade_uninstall_idempotent(self):
        self.assertEqual(self.manage()['sharedSkill'], 'installed')
        self.assertEqual(self.manage()['plugin'], 'reused')
        result = self.manage('upgrade', 1)
        self.assertEqual(result['skillVersion'], 'v0.90.1')
        self.assertEqual(install.read_json(self.plugin / 'release-version.json')['skillFiles'], install.tree(self.skill))
        self.assertEqual(install.inventory(self.binary, self.home, self.plugin)['version'], '0.90.1')
        self.assertEqual(self.manage('uninstall')['plugin'], 'removed')
        self.assertTrue(self.skill.is_dir())
        self.assertFalse(self.plugin.exists())
        self.assertEqual(self.manage('uninstall')['plugin'], 'absent')

    def test_shared_and_foreign_content(self):
        install.extracted_skill(self.bundles[0] / 'skill.zip', self.skill)
        self.assertEqual(self.manage()['sharedSkill'], 'reused')
        with self.assertRaisesRegex(ValueError, '协调更新'):
            self.manage('upgrade', 1)
        self.manage('uninstall')
        self.assertTrue((self.skill / 'SKILL.md').is_file())
        (self.skill / 'added.txt').write_text('保留文件')
        with self.assertRaisesRegex(ValueError, '公共 CLI'):
            self.manage()
        self.assertFalse(self.plugin.exists())

    def test_modified_install_is_preserved(self):
        self.manage()
        (self.plugin / 'modified.txt').write_text('local edits')
        with self.assertRaisesRegex(ValueError, '来源或内容'):
            self.manage('uninstall')
        self.assertTrue((self.plugin / 'modified.txt').is_file())

    def test_failed_host_upgrade_rolls_back(self):
        self.manage()
        original = install.run_agy
        def fail_new(binary, args, home, **kwargs):
            if args[0] == 'install' and install.read_json(Path(args[1]) / 'plugin.json')['version'] == '0.90.1':
                raise ValueError('injected failure')
            return original(binary, args, home)
        with patch.object(install, 'run_agy', side_effect=fail_new):
            with self.assertRaisesRegex(ValueError, 'injected failure'):
                self.manage('upgrade', 1)
        self.assertEqual(self.manage()['plugin'], 'reused')
        self.assertEqual(install.read_json(self.skill / 'scripts/release-version.json')['version'], 'v0.90.0')
        self.assertFalse((self.state / 'pending').exists())

    def fail_host_during_install(self):
        original = install.run_agy
        failed = False

        def unavailable(binary, args, home, **kwargs):
            nonlocal failed
            if args[0] == 'install':
                failed = True
            if failed:
                raise ValueError('host unavailable')
            return original(binary, args, home)

        return patch.object(install, 'run_agy', side_effect=unavailable)

    def test_first_install_host_offline_preserves_original_absence(self):
        with self.fail_host_during_install(), self.assertRaisesRegex(ValueError, 'host unavailable'):
            self.manage()
        self.assertFalse(self.skill.exists())
        self.assertTrue((self.state / 'pending/journal.json').exists())
        self.assertFalse((self.state / 'receipt.json').exists())
        self.assertEqual(self.manage()['plugin'], 'installed')
        self.assertFalse((self.state / 'pending').exists())
        self.assertEqual(self.manage()['plugin'], 'reused')

    def test_upgrade_host_offline_restores_exact_skill_then_retries(self):
        self.manage()
        def contents():
            return {p.relative_to(self.skill): p.read_bytes() for p in self.skill.rglob('*') if p.is_file()}
        before = contents()
        receipt = (self.state / 'receipt.json').read_bytes()
        with self.fail_host_during_install():
            for attempt in range(2):
                with self.subTest(attempt=attempt), self.assertRaisesRegex(ValueError, 'host unavailable'):
                    self.manage('upgrade', 1)
                self.assertEqual(contents(), before)
                self.assertTrue((self.state / 'pending/journal.json').exists())
                self.assertEqual((self.state / 'receipt.json').read_bytes(), receipt)
        self.assertEqual(self.manage('upgrade', 1)['skillVersion'], 'v0.90.1')
        self.assertFalse((self.state / 'pending').exists())
        self.assertEqual(self.manage('upgrade', 1)['plugin'], 'reused')

    def test_mixed_and_tampered_packages_refused(self):
        mixed = self.home.parent / 'mixed'
        shutil.copytree(self.bundles[0], mixed)
        shutil.copyfile(self.bundles[1] / 'skill.zip', mixed / 'skill.zip')
        with self.assertRaisesRegex(ValueError, '摘要或版本批次'):
            install.manage('install', self.home, self.binary, mixed)
        self.assertFalse(self.skill.exists())
        shutil.copyfile(self.bundles[0] / 'skill.zip', mixed / 'skill.zip')
        (mixed / 'plugin/view.js').write_text('damaged')
        with self.assertRaisesRegex(ValueError, '摘要或版本批次'):
            install.manage('install', self.home, self.binary, mixed)
        self.assertFalse(self.plugin.exists())


def verify_artifacts(previous, final, skill_archive, binary, evidence):
    """Exercise two real distributable archives using the official CLI and an empty profile."""
    with tempfile.TemporaryDirectory(prefix='worklog-agy-lifecycle-') as storage:
        root = Path(storage).resolve()
        home = root / 'profile'
        home.mkdir()
        env = install.profile_environment(home)
        report = {'agyCli': subprocess.check_output([str(binary), '--version'], cwd=home, env=env, text=True).strip(),
                  'previousSha256': install.digest(previous.read_bytes()), 'candidateSha256': install.digest(final.read_bytes())}
        def installed(command, bundle):
            output = subprocess.check_output([sys.executable, '-B', str(bundle / 'install.py'), command,
                                             '--home', str(home), '--agy', str(binary)], cwd=home, env=env, text=True)
            return json.loads(output)
        before, current = root / 'previous', root / 'candidate'
        for archive, extracted in ((previous, before), (final, current)):
            with ZipFile(archive) as zipped:
                zipped.extractall(extracted)
        if (current / 'skill.zip').read_bytes() != skill_archive.read_bytes():
            raise ValueError('Agy 随包 Skill ZIP 与最终四端共用 ZIP 不匹配。')
        report['skillZipMatches'] = True
        report['firstInstall'] = installed('install', before)
        report['upgrade'] = installed('upgrade', current)
        report['repeat'] = installed('install', current)
        report['skillSha256'] = install.digest((current / 'skill.zip').read_bytes())
        skill, plugin, _ = install.paths_for(home)
        entry = install.inventory(binary, home, plugin)
        assert entry['mcpServers'] == ['worklog'] and entry['enabled']
        assert entry['version'] == report['upgrade']['version'] and (skill / 'SKILL.md').is_file()
        report['registered'] = dict(entry, path='~/' + str(plugin.relative_to(home)))
        report['installedCli'] = json.loads(subprocess.check_output([
            sys.executable, '-B', str(skill / 'scripts/worklog.py'), 'release-version'], cwd=home, env=env, text=True))['result']
        config = install.read_json(plugin / 'mcp_config.json')['mcpServers'][install.PLUGIN]
        args = [arg.replace('${PLUGIN_ROOT}', str(plugin)) for arg in config['args']]
        with subprocess.Popen([config['command'], *args], env=env, cwd=home, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
            def request(number, method, params):
                proc.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': number, 'method': method, 'params': params}) + '\n')
                proc.stdin.flush()
                return json.loads(proc.stdout.readline())['result']
            report['installedStdio'] = request(1, 'initialize', {})['serverInfo']
            names = ['open_worklog_agy_dashboard', 'open_worklog_agy_project']
            report['entrypointStates'] = [request(i + 2, 'tools/call', {'name': name, 'arguments': {}})
                                         ['structuredContent']['state'] for i, name in enumerate(names)]
            assert report['entrypointStates'] == ['ready', 'ready']
            path = skill / 'scripts/release-version.json'
            saved = path.read_bytes()
            try:
                path.write_text('{"version":"v0.9.0"}')
                report['hotSwap'] = request(4, 'tools/call', {'name': names[0], 'arguments': {}})['structuredContent']
                assert report['hotSwap']['code'] == 'runtime_batch_mismatch'
            finally:
                path.write_bytes(saved)
                proc.stdin.close()
        report['uninstall'] = installed('uninstall', current)
        report['repeatUninstall'] = installed('uninstall', current)
        report['afterUninstall'] = json.loads(install.run_agy(binary, ['list', '--json'], home))
        report['sharedSkillIntact'] = install.tree(skill) == install.read_json(current / 'bundle.json')['skillFiles']
        assert report['repeat']['plugin'] == 'reused' and not report['afterUninstall'] and report['sharedSkillIntact']
        report['scope'] = 'Official Agy CLI registration and installed stdio with PLUGIN_ROOT expanded by this probe; desktop rendering is separately verified.'
        evidence.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    if '--bundle' in sys.argv:
        parser = argparse.ArgumentParser()
        parser.add_argument('--bundle', required=True, type=Path)
        parser.add_argument('--previous-bundle', required=True, type=Path)
        parser.add_argument('--skill', required=True, type=Path)
        parser.add_argument('--agy', required=True, type=Path)
        parser.add_argument('--evidence', required=True, type=Path)
        args = parser.parse_args()
        verify_artifacts(args.previous_bundle, args.bundle, args.skill, args.agy, args.evidence)
    else:
        unittest.main()
