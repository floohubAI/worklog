from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from scripts import worklog_delivery as delivery
from worklog_install_manifest import archive_files, digest, dsh_compatibility, read_manifest
from worklog_schedule import runtime_payload


spec = spec_from_file_location("worklog_install_cli", delivery.ROOT / "scripts/install-worklog.py")
installer = module_from_spec(spec)
spec.loader.exec_module(installer)

class DeliveryEvidenceTests(unittest.TestCase):
    def test_profiles_build_the_same_components_with_fixed_sources_and_one_public_skill(self):
        versions = {"skill": "v0.90.46", "codex": "0.90.47", "dsh": "0.90.48", "opencode": "0.90.49",
                    "agy": "0.90.50"}
        original_git = delivery.git
        for profile in delivery.PROFILES:
            with self.subTest(profile=profile), TemporaryDirectory() as temporary:
                def clean_checkout(root, *args):
                    if root == delivery.ROOT and args == ("status", "--porcelain"):
                        return ""
                    return original_git(root, *args)

                root = Path(temporary).resolve() / profile
                with (patch.object(delivery, "git", side_effect=clean_checkout),
                      patch.object(delivery, "build_package", wraps=delivery.build_package) as public_builder):
                    manifest = read_manifest(delivery.build_delivery(
                        root, "t043-packaging-test", versions, profile=profile, product_version="v0.90.45",
                    ))
                public_builder.assert_called_once()
                self.assertEqual(manifest["productVersion"], "v0.90.45")
                self.assertEqual(manifest["profile"], profile)
                parts = manifest["components"]
                self.assertEqual({name: part["version"] for name, part in parts.items()}, versions)
                self.assertEqual([name for name, part in parts.items() if part["bundle_skill"]], ["dsh"])
                self.assertTrue(all(part["sourceCommit"] == manifest["sourceCommit"] for part in parts.values()))

                skill = root / parts["skill"]["path"]
                self.assertEqual(digest(skill.read_bytes()), parts["skill"]["sha256"])
                public_files = archive_files(skill, prefix="worklog/")
                self.assertEqual(delivery.digests(public_files), parts["skill"]["files"])
                with TemporaryDirectory() as installed:
                    installed = Path(installed)
                    for name, data in public_files.items():
                        if name.startswith("scripts/"):
                            path = installed / name.removeprefix("scripts/")
                            path.write_bytes(data)
                    _, _, schedule = runtime_payload(installed)
                for name in ("worklog_memory_codex.py", "worklog_memory_dsh.py", "worklog_memory_dsh_profile.json",
                             "worklog_memory_opencode.py"):
                    self.assertEqual(digest(schedule[name]), parts["skill"]["files"][f"scripts/{name}"])

                public_version = json.loads(public_files["scripts/release-version.json"])
                self.assertEqual(public_version["productVersion"], "v0.90.45")
                self.assertEqual(public_version["deliveryProfile"], profile)
                self.assertEqual(public_version["version"], versions["skill"])
                for retired in ("execution", "transaction", "batch"):
                    self.assertNotIn(f"scripts/worklog_update_{retired}.py", parts["skill"]["files"])

                codex = parts["codex"]
                self.assertNotIn("worklog-skill.zip", codex["files"])
                self.assertEqual(codex["marketplaceFiles"], delivery.digests(
                    delivery.tree_files(root / "codex-marketplace"),
                ))
                unified_archive = root / "worklog-codex-gui-v0.90.47-full.zip"
                with ZipFile(unified_archive) as archive:
                    self.assertFalse(any(path.endswith("worklog-skill.zip") for path in archive.namelist()))
                # The remote ZIP is sealed by the same builder. Use its local mirror
                # to exercise extraction and full payload verification without a release.
                zip_entry = {**codex, "channel": "codex-zip", "path": unified_archive.name,
                             "source": unified_archive.name, "sha256": digest(unified_archive.read_bytes())}
                marketplace = installer.stage_payload("codex", root, zip_entry, manifest,
                                                      root.parent / "codex-zip-staging", {}, ())
                self.assertEqual(delivery.digests(marketplace), codex["marketplaceFiles"])
                independent = manifest["standalone"]
                self.assertEqual(digest((root / independent["codex"]["zip"]).read_bytes()),
                                 independent["codex"]["sha256"])
                with ZipFile(root / independent["agy"]["zip"]) as archive:
                    self.assertEqual(archive.read("skill.zip"), skill.read_bytes())
                agy_entry = {**parts["agy"], "source": parts["agy"]["path"]}
                staged_agy = installer.stage_payload("agy", root, agy_entry, manifest,
                                                     root.parent / "agy-staging", {}, ())
                self.assertEqual(delivery.digests(delivery.tree_files(staged_agy)), agy_entry["files"])
                self.assertEqual(agy_entry["sha256"], independent["agy"]["sha256"])
                self.assertEqual(agy_entry["path"], independent["agy"]["zip"])
                dsh = parts["dsh"]
                packaged_dsh = archive_files(root / dsh["path"], prefix="package/", tar=True)
                self.assertEqual(dsh["compatibility"], {})
                self.assertEqual(dsh_compatibility(json.loads(packaged_dsh["package.json"])), {})
                staged_dsh = installer.stage_payload("dsh", root, {**dsh, "channel": "local-tgz", "source": dsh["path"]},
                                                     manifest, root.parent / "dsh-staging", {}, ())
                self.assertEqual(staged_dsh[1], packaged_dsh)
                self.assertEqual(parts["opencode"]["revision"], delivery.git(root / "opencode-source", "rev-parse", "HEAD"))

                if profile == "release":
                    self.assertIn("/download/v0.90.45/", parts["skill"]["source"])
                    self.assertEqual(codex["channel"], "codex-zip")
                    self.assertTrue(parts["agy"]["source"].endswith("/worklog-agy-0.90.50-local.zip"))
                    self.assertEqual(dsh["source"], "worklog-dsh@0.90.48")
                    self.assertIn("#" + parts["opencode"]["revision"], parts["opencode"]["source"])
                else:
                    self.assertEqual(codex["source"], "codex-marketplace")
                    self.assertEqual(parts["agy"]["source"], parts["agy"]["path"])
                    self.assertEqual(dsh["source"], dsh["path"])
                    self.assertEqual(parts["opencode"]["source"], "opencode-source")

    def test_v2_keeps_legacy_components_and_v3_requires_compatible_agy_zip(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            with patch.object(delivery, "git", wraps=delivery.git) as checkout:
                original = checkout._mock_wraps
                checkout.side_effect = lambda folder, *args: (
                    "" if folder == delivery.ROOT and args == ("status", "--porcelain") else original(folder, *args)
                )
                manifest_path = delivery.build_delivery(
                    root / "package", "t041-packaging-test",
                    {"skill": "v0.90.46", "codex": "0.90.46", "dsh": "0.90.46", "opencode": "0.90.46"},
                )
            payload = read_manifest(manifest_path)
            self.assertEqual(payload["components"]["agy"]["version"], "0.90.46")
            payload["standalone"]["agy"]["sha256"] = "0" * 64
            manifest_path.write_bytes(delivery.json_bytes(payload))
            with self.assertRaisesRegex(ValueError, "配套独立"):
                read_manifest(manifest_path)
            del payload["components"]["agy"]
            manifest_path.write_bytes(delivery.json_bytes(payload))
            with self.assertRaisesRegex(ValueError, "组件"):
                read_manifest(manifest_path)
            payload["schema"] = 2
            legacy = {"versions": ["0.2.2-rc.5", "0.3.0-rc.3"]}
            payload["components"]["dsh"]["compatibility"] = legacy
            manifest_path.write_bytes(delivery.json_bytes(payload))
            old_components = read_manifest(manifest_path)["components"]
            self.assertNotIn("agy", old_components)
            self.assertEqual(old_components["dsh"]["compatibility"], legacy)
            self.assertEqual(dsh_compatibility({"engines": {"dsh": "0.2.2-rc.5 || 0.3.0-rc.3"}}), legacy)
            with self.assertRaisesRegex(ValueError, "peerDependencies"):
                dsh_compatibility({"peerDependencies": {"@deepseek-ai/dsh-client-ui-layout": "^0.3.0"}})

    def test_temporary_source_override_is_fixed_and_bundle_policy_enforced(self):
        options = delivery.profile_options("local-test", {"dsh": {
            "channel": "npm", "source": "worklog-dsh@{version}", "registry": "https://registry.example.invalid",
        }})
        self.assertEqual(options["dsh"]["registry"], "https://registry.example.invalid")
        self.assertEqual(options["dsh"]["channel"], "npm")
        with self.assertRaisesRegex(ValueError, "bundle_skill"):
            delivery.profile_options("local-test", {"dsh": {"bundle_skill": False}})
        with self.assertRaisesRegex(ValueError, "渠道"):
            delivery.profile_options("local-test", {"dsh": {"channel": "git"}})


    def test_remote_source_must_match_selected_channel_and_commit(self):
        path = Path("worklog-dsh-0.90.48.tgz")
        for source in ("worklog-dsh@latest", "https://example.invalid/latest.tgz"):
            with self.assertRaisesRegex(ValueError, "固定版本"):
                delivery.check_source("npm", source, path, "0.90.48", {}, {
                    "registry": "https://registry.example.invalid",
                })
        selector = "git+https://example.invalid/worklog.git#main::path:gui/opencode"
        with self.assertRaisesRegex(ValueError, "固定版本"):
            delivery.check_source("git", selector, path, "0.90.48", {"revision": "a" * 40}, {})


if __name__ == "__main__":
    unittest.main()
