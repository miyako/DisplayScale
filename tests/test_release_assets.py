"""Publication verifies downloaded bytes and full host contracts; gh is always mocked."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_config
import release_assets
import test_delivery
import test_host_runner


class ReleaseAssetsTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_delivery.DeliveryTests("test_matrix_only_selected_language")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.revision = "a" * 40
        contract = self.root / "tests/host/contract.json"
        contract.parent.mkdir(parents=True)
        contract.write_text(json.dumps(test_host_runner.CONTRACT))
        self.build_report(self.fixture.package(), "Darwin")

    def build_report(self, archive, system):
        self.evidence = archive.with_suffix(".acceptance.json")
        self.report = {
            "schema": 1, "scope": "hosted", "commit": self.revision,
            "host": {"system": system, "machine": "x86_64" if system == "Windows" else "arm64"},
            "finished": True, "result": "partial", "release_ready": False,
            "configuration": self.fixture.config,
            "steps": {
                "assembly": {"status": "passed"}, "package": {"status": "passed"},
                "compile": {"status": "passed", "details": self.fixture.status},
                "source_host": {"status": "passed", "details": test_host_runner.valid_status(False)},
                "compiled_host": {"status": "passed", "details": test_host_runner.valid_status(True)},
                "signing": {"status": "not_run"},
            },
            "assets": [{"path": "dist/" + archive.name, "sha256": release_assets.sha256(archive),
                        "bytes": archive.stat().st_size}],
        }
        for target in release_assets.resource_targets(self.fixture.config):
            self.report["steps"]["cli_test_" + target] = {
                "status": "passed", "details": {
                    "target": target, "execution": "passed", "commit": self.revision,
                    "source_sha256": release_assets.source_digest(self.root)}}
        self.report["artifact"] = self.report["assets"][0]
        self.save()

    def save(self):
        self.evidence.write_text(json.dumps(self.report))

    def verify(self, signed=False):
        with patch.object(release_assets, "commit", return_value=self.revision):
            return release_assets.verify_assets(
                self.root, "owner/example-component", "0.1.0", self.revision, signed)

    def test_unsigned_exact_bytes_and_complete_contract_pass_without_secrets(self):
        with patch.dict("os.environ", {}, clear=True):
            assets = self.verify()
        self.assertEqual([path.name for path in assets],
                         ["example-component.zip", "example-component.acceptance.json"])

    def windows_release(self):
        self.fixture.windows_scope()
        self.fixture.build_fixture("windows-x64", test_delivery.synthetic_pe())
        ci_config.assemble(self.root)
        self.fixture.status["targets"] = ["x86_64_generic"]
        self.fixture.write_status()
        self.build_report(self.fixture.package(), "Windows")
        self.report["steps"]["windows_4d"] = {"status": "passed"}
        self.save()

    def test_windows_only_release_requires_native_windows_x86_64_host_evidence(self):
        self.windows_release()
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(len(self.verify()), 2)
        original = copy.deepcopy(self.report)
        for change, message in (
                (lambda report: report["host"].update(system="Darwin"), "native Windows 4D"),
                (lambda report: report["host"].update(system="Linux"), "native Windows or macOS"),
                (lambda report: report.pop("host"), "native Windows or macOS"),
                (lambda report: report["steps"]["windows_4d"].update(status="not_run"), "windows_4d"),
                (lambda report: report["steps"]["compile"]["details"].update(
                    targets=["x86_64_generic", "arm64_macOS_lib"]), "compiler targets"),
                (lambda report: report["steps"]["compile"]["details"].update(
                    targets=["arm64_macOS_lib"]), "compiler targets"),
                (lambda report: report["steps"]["compile"]["details"].update(
                    targets=["x86_64_generic", "x86_64_generic"]), "compiler targets")):
            self.report = copy.deepcopy(original)
            change(self.report)
            self.save()
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.verify()

    def test_x86_64_only_compile_is_not_accepted_for_macos_resource_targets(self):
        self.report["steps"]["compile"]["details"]["targets"] = ["x86_64_generic"]
        self.save()
        with self.assertRaisesRegex(ValueError, "compiler targets"):
            self.verify()

    def test_false_finished_wrong_commit_and_source_shaped_host_are_rejected(self):
        original = copy.deepcopy(self.report)
        for field, value in (("finished", False), ("finished", 1), ("commit", "b" * 40),
                             ("result", "failed"), ("scope", "local")):
            self.report = {**copy.deepcopy(original), field: value}
            self.save()
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.verify()
        self.report = original
        self.report["steps"]["compiled_host"]["details"]["compiled"] = False
        self.save()
        with self.assertRaisesRegex(ValueError, "exact compiled"):
            self.verify()

    def test_missing_negative_assertion_and_compiler_provenance_fail(self):
        original = copy.deepcopy(self.report)
        del self.report["steps"]["source_host"]["details"]["rejectedNul"]
        self.save()
        with self.assertRaisesRegex(ValueError, "missing host contract"):
            self.verify()
        self.report = original
        del self.report["steps"]["compile"]["details"]["output_sha256"]
        self.save()
        with self.assertRaisesRegex(ValueError, "compiler targets"):
            self.verify()

    def test_cross_only_or_other_source_native_evidence_fails(self):
        details = self.report["steps"]["cli_test_windows-x64"]["details"]
        original = details.copy()
        for field, value in (("execution", "not_run"), ("commit", "b" * 40),
                             ("source_sha256", "0" * 64)):
            details.clear()
            details.update({**original, field: value})
            self.save()
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "native build evidence"):
                self.verify()

    def test_tampered_extra_or_traversal_assets_fail(self):
        archive = self.root / self.report["artifact"]["path"]
        original = archive.read_bytes()
        archive.write_bytes(original + b"tamper")
        with self.assertRaisesRegex(ValueError, "accepted bytes"):
            self.verify()
        archive.write_bytes(original)
        self.report["assets"][0]["path"] = "../outside.zip"
        self.save()
        with self.assertRaisesRegex(ValueError, "exact policy-required"):
            self.verify()
        self.report["assets"][0]["path"] = "dist/" + archive.name
        self.save()
        (archive.parent / "unexpected.zip").write_bytes(b"unvalidated")
        with self.assertRaisesRegex(ValueError, "unvalidated assets"):
            self.verify()

    def test_policy_cannot_downgrade_or_approve_missing_signed_assets(self):
        with self.assertRaisesRegex(ValueError, "signing"):
            self.verify(signed=True)
        self.report["steps"]["signing"] = {"status": "passed"}
        self.report["steps"]["signing_proof"] = {"status": "passed"}
        self.report["steps"]["unsigned_compiled_host"] = {
            "status": "passed", "details": test_host_runner.valid_status(True)}
        self.save()
        with self.assertRaisesRegex(ValueError, "unsigned publication"):
            self.verify()
        with self.assertRaisesRegex(ValueError, "policy-required"):
            self.verify(signed=True)

    def test_publication_rechecks_version_policy_without_secrets(self):
        (self.root / "release-policy.json").write_text(
            '{"schema":1,"apple_notarized_versions":["0.1.0"]}')
        with self.assertRaisesRegex(ValueError, "cannot downgrade"):
            self.verify()

    def signed_assets(self):
        name = "example-component"
        dmg = self.root / "dist" / (name + ".dmg")
        dmg.write_bytes(b"synthetic DMG, not Apple evidence")
        proof = {
            "schema": 1, "version": "0.1.0", "sourceSHA": self.revision, "releaseTag": "0.1.0",
            "unsignedCompileInputSHA256": self.fixture.status["input_sha256"],
            "unsignedZIPHashSHA256": "0" * 64, "hostValidation": "required-after-signing",
            "notarization": {"status": "Accepted", "submissionUUID": "12345678-1234-4321-8765-123456789abc"},
            "dmg": {"stapled": True, "validated": True, "sha256": release_assets.sha256(dmg)},
            "zip": {"stapled": False, "notarizedViaDMG": True, "origin": "final-mounted-accepted-DMG",
                    "sha256": self.report["artifact"]["sha256"]},
            "signedFiles": [{"path": path, "sha256": hashlib.sha256(path.encode()).hexdigest(),
                             "verified": True} for path in (
                "Contents/Resources/bin/macOS/example-cli", "Contents/Libraries/lib4d-arm64.dylib")],
        }
        signing = dmg.with_name(name + "-signing.json")
        signing.write_text(json.dumps(proof))
        self.report["unsigned_artifact"] = {"path": "dist/" + name + ".zip", "sha256": "0" * 64}
        self.report["steps"]["signing"] = {"status": "passed"}
        self.report["steps"]["signing_proof"] = {"status": "passed", "details": proof}
        self.report["steps"]["unsigned_compiled_host"] = {
            "status": "passed", "details": test_host_runner.valid_status(True)}
        self.report["assets"] += [
            {"path": "dist/" + path.name, "sha256": release_assets.sha256(path),
             "bytes": path.stat().st_size} for path in (dmg, signing)]
        self.save()
        return signing, proof

    def test_signed_publication_requires_proof_and_separate_final_host(self):
        signing, proof = self.signed_assets()
        self.assertEqual(len(self.verify(signed=True)), 4)
        original = copy.deepcopy(proof)
        for section, field, value in (
                ("notarization", "status", "Rejected"), ("notarization", "submissionUUID", "bad"),
                ("dmg", "stapled", False), ("dmg", "validated", 1), ("dmg", "sha256", "0" * 64),
                ("zip", "origin", "staged-copy"), ("zip", "stapled", True)):
            altered = copy.deepcopy(original)
            altered[section][field] = value
            signing.write_text(json.dumps(altered))
            asset = self.report["assets"][-1]
            asset.update(sha256=release_assets.sha256(signing), bytes=signing.stat().st_size)
            self.save()
            with self.subTest(section=section, field=field), self.assertRaises(ValueError):
                self.verify(signed=True)
        proof = copy.deepcopy(original)
        proof["signedFiles"][0]["verified"] = False
        signing.write_text(json.dumps(proof))
        self.report["assets"][-1].update(
            sha256=release_assets.sha256(signing), bytes=signing.stat().st_size)
        self.save()
        with self.assertRaisesRegex(ValueError, "hashed, verified CLI"):
            self.verify(signed=True)
        for update in ({"sha256": "0" * 63}, {"sha256": "A" * 64}, {"sha256": None}):
            proof = copy.deepcopy(original)
            proof["signedFiles"][0].update(update)
            signing.write_text(json.dumps(proof))
            self.report["assets"][-1].update(
                sha256=release_assets.sha256(signing), bytes=signing.stat().st_size)
            self.save()
            with self.subTest(update=update), self.assertRaisesRegex(ValueError, "hashed, verified CLI"):
                self.verify(signed=True)

    def test_legacy_prefixed_signing_proof_cannot_approve_new_release(self):
        signing, proof = self.signed_assets()
        proof["releaseTag"] = "v0.1.0"
        signing.write_text(json.dumps(proof))
        self.report["steps"]["signing_proof"]["details"] = proof
        self.report["assets"][-1].update(
            sha256=release_assets.sha256(signing), bytes=signing.stat().st_size)
        self.save()
        with self.assertRaisesRegex(ValueError, "release provenance"):
            self.verify(signed=True)

    def test_prefixed_publication_never_creates_tag_or_release(self):
        with patch.object(release_assets, "create_release_tag") as tag, patch.object(
                release_assets.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "without a v prefix"):
                release_assets.publish(self.root, "owner/example-component", "v0.1.0",
                                       self.revision, create_tag=True)
            tag.assert_not_called()
            run.assert_not_called()

    def test_gh_receives_only_verified_literal_assets_and_existing_tag(self):
        with patch.object(release_assets, "commit", return_value=self.revision), patch.object(
                release_assets, "verify_tag") as tag, patch.object(
                release_assets.subprocess, "run") as run:
            release_assets.publish(self.root, "owner/example-component", "0.1.0", self.revision)
        tag.assert_called_once_with(self.root, "0.1.0", self.revision)
        arguments = run.call_args.args[0]
        self.assertEqual(arguments[:4], ["gh", "release", "create", "0.1.0"])
        self.assertIn("--verify-tag", arguments)
        self.assertIn(str(self.evidence), arguments)
        self.assertNotIn("shell", run.call_args.kwargs)
        self.assertNotIn("*.zip", arguments)

    def test_publish_always_signs_and_requires_windows_host_before_release(self):
        workflow = (ROOT / ".github/workflows/publish.yml").read_text()
        self.assertIn("sign_release.py policy --root . --require-apple-signing", workflow)
        self.assertIn("--require-apple-signing --create-tag --publish", workflow)
        self.assertIn("needs: [version, compile, windows-host]", workflow)
        self.assertIn("accept_package.py", workflow)
        self.assertLess(workflow.index("sign_release.py policy"), workflow.index("git commit"))
        self.assertEqual(workflow.count("secrets."), 7)
        self.assertLess(workflow.index("name: Source host, both-target compile, package, sign"),
                        workflow.index("secrets."))
        self.assertIn("scripts/release_assets.py", workflow)
        self.assertNotIn("continue-on-error", workflow)

    def test_new_tag_is_created_only_after_assets_pass_and_before_release(self):
        order = []
        with patch.object(release_assets, "verify_assets", side_effect=lambda *args: order.append("assets") or [
                self.evidence]), patch.object(
                release_assets, "create_release_tag", side_effect=lambda *args: order.append("tag")), patch.object(
                release_assets.subprocess, "run", side_effect=lambda *args, **kwargs: order.append("release")):
            release_assets.publish(self.root, "owner/example-component", "0.1.0",
                                   self.revision, create_tag=True)
        self.assertEqual(order, ["assets", "tag", "release"])

    def test_invalid_assets_or_tag_collision_never_create_release(self):
        with patch.object(release_assets, "verify_assets", side_effect=ValueError("asset mismatch")), patch.object(
                release_assets, "create_release_tag") as tag, patch.object(
                release_assets.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "asset mismatch"):
                release_assets.publish(self.root, "owner/example-component", "0.1.0",
                                       self.revision, create_tag=True)
            tag.assert_not_called()
            run.assert_not_called()
        with patch.object(release_assets, "verify_assets", return_value=[self.evidence]), patch.object(
                release_assets, "create_release_tag", side_effect=ValueError("collision")), patch.object(
                release_assets.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "collision"):
                release_assets.publish(self.root, "owner/example-component", "0.1.0",
                                       self.revision, create_tag=True)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
