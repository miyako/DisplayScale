"""Windows Authenticode signing regressions use synthetic evidence and mocked GitHub API only."""
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import windows_signing as signing  # noqa: E402
import verify_signed_windows_artifact as verifier  # noqa: E402


def make_pe(marker):
    data = bytearray(128)
    data[:2] = b"MZ"
    data[60:64] = (64).to_bytes(4, "little")
    data[64:68] = b"PE\0\0"
    data[68:70] = (0x8664).to_bytes(2, "little")
    data[88:90] = (0x20B).to_bytes(2, "little")
    data[90:90 + len(marker)] = marker
    return bytes(data)


def source_block(commit):
    return {
        "repository": signing.REPOSITORY,
        "repository_id": signing.REPOSITORY_ID,
        "owner_id": signing.OWNER_ID,
        "workflow_ref": signing.CANARY_WORKFLOW_REF,
        "service_workflow_ref": signing.CENTRAL_WORKFLOW,
        "ref": "refs/heads/main",
        "event": "workflow_dispatch",
        "commit": commit,
        "run_id": "12345",
        "run_attempt": "2",
        "artifact_id": "67890",
        "artifact_sha256": "1" * 64,
        "policy_ref": signing.CENTRAL_POLICY_REF,
        "policy_sha": "b" * 40,
    }


def signature_block():
    return {
        "path": signing.EXECUTABLE,
        "valid": True,
        "subject": signing.PUBLISHER_SUBJECT,
        "profile_eku": signing.PROFILE_EKU,
        "signer_thumbprint": "THUMBPRINT",
        "signer_root_sha256": signing.SIGNER_ROOT_SHA256,
        "timestamped": True,
        "timestamp_subject": "CN=Microsoft Timestamp",
        "timestamp_root_sha256": signing.TIMESTAMP_ROOT_SHA256,
    }


def evidence_block(commit, original, signed, source=None):
    return {
        "schema_version": 1,
        "source": dict(source or source_block(commit)),
        "files": [{
            "path": signing.EXECUTABLE,
            "original_sha256": hashlib.sha256(original).hexdigest(),
            "signed_sha256": hashlib.sha256(signed).hexdigest(),
            "signature": signature_block(),
        }],
    }


class SignedArtifactDownloadTests(unittest.TestCase):
    def test_id_based_downloads_extract_directly_into_verified_paths(self):
        downloads = (
            (".github/workflows/windows-signing.yml", "Download the exact signed artifact",
             "needs.sign.outputs.signed-artifact-id", "signed-artifact"),
            (".github/workflows/publish.yml", "Download the exact signed artifact",
             "needs.windows-sign.outputs.signed-artifact-id", "signed-artifact"),
        )
        for workflow, name, artifact_id, path in downloads:
            with self.subTest(workflow=workflow):
                contents = (ROOT / workflow).read_text(encoding="utf-8")
                step = re.search(
                    rf"(?m)^      - name: {re.escape(name)}\n"
                    r"((?:        .*\n|\n)*)",
                    contents,
                )
                self.assertIsNotNone(step, f"Missing download step in {workflow}")
                self.assertIn(f"artifact-ids: ${{{{ {artifact_id} }}}}", step.group(1))
                self.assertIn(f"path: {path}\n", step.group(1))
                self.assertIn("merge-multiple: true\n", step.group(1))

    def test_central_service_is_pinned_by_full_commit_sha(self):
        for workflow in (".github/workflows/windows-signing.yml", ".github/workflows/publish.yml"):
            with self.subTest(workflow=workflow):
                contents = (ROOT / workflow).read_text(encoding="utf-8")
                self.assertIn("miyako/4d-windows-signing/.github/workflows/sign-windows.yml@"
                              + signing.CENTRAL_WORKFLOW_SHA, contents)

    def test_unsigned_artifacts_follow_the_exact_service_contract(self):
        pattern = (r"name: windows-unsigned-\$\{\{ github\.run_id \}\}-"
                   r"\$\{\{ github\.run_attempt \}\}")
        for workflow in (".github/workflows/windows-signing.yml", ".github/workflows/publish.yml"):
            with self.subTest(workflow=workflow):
                contents = (ROOT / workflow).read_text(encoding="utf-8")
                self.assertIsNotNone(re.search(pattern, contents), workflow)
                self.assertIn("compression-level: 0", contents)


class ArtifactFixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        # Resolve so no symlinked macOS /var ancestry trips provenance checks.
        self.root = Path(self.temp.name).resolve() / "artifact"
        (self.root / "original").mkdir(parents=True)
        (self.root / "signed").mkdir()
        self.original = make_pe(b"unsigned")
        self.signed = make_pe(b"signed")
        (self.root / "original" / signing.EXECUTABLE).write_bytes(self.original)
        (self.root / "signed" / signing.EXECUTABLE).write_bytes(self.signed)
        self.commit = "a" * 40

    def tearDown(self):
        self.temp.cleanup()

    def write_evidence(self, evidence):
        (self.root / "evidence.json").write_text(
            json.dumps(evidence, ensure_ascii=False), encoding="utf-8")

    def valid_evidence(self):
        return evidence_block(self.commit, self.original, self.signed)


class ValidateEvidenceTests(ArtifactFixture, unittest.TestCase):
    def test_accepts_exact_central_evidence_and_file_layout(self):
        self.write_evidence(self.valid_evidence())
        evidence = signing.validate_evidence(self.root, expected_commit=self.commit)
        self.assertEqual(evidence["files"][0]["path"], signing.EXECUTABLE)

    def test_binds_expected_unsigned_build_bytes(self):
        self.write_evidence(self.valid_evidence())
        with self.assertRaisesRegex(ValueError, "expected unsigned build bytes"):
            signing.validate_evidence(self.root, expected_original_sha256="f" * 64)
        evidence = signing.validate_evidence(
            self.root, expected_original_sha256=hashlib.sha256(self.original).hexdigest())
        self.assertEqual(len(evidence["files"]), 1)

    def test_binds_the_unsigned_artifact_uploaded_in_this_run(self):
        self.write_evidence(self.valid_evidence())
        evidence = signing.validate_evidence(
            self.root, expected_unsigned_artifact=("67890", "1" * 64))
        self.assertIsNotNone(evidence)
        with self.assertRaisesRegex(ValueError, "unsigned artifact"):
            signing.validate_evidence(self.root,
                                      expected_unsigned_artifact=("67890", "2" * 64))

    def test_rejects_unexpected_file_layout(self):
        self.write_evidence(self.valid_evidence())
        (self.root / "extra.txt").write_text("surprise", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unexpected file layout"):
            signing.validate_evidence(self.root)

    def test_rejects_malformed_source_metadata(self):
        evidence = self.valid_evidence()
        evidence["source"] = "not-an-object"
        self.write_evidence(evidence)
        with self.assertRaisesRegex(ValueError, "source metadata is malformed"):
            signing.validate_evidence(self.root)

    def test_rejects_foreign_caller_and_service_workflow(self):
        evidence = self.valid_evidence()
        evidence["source"]["workflow_ref"] = signing.PUBLISH_WORKFLOW_REF.replace(
            "DisplayScale", "Elsewhere")
        self.write_evidence(evidence)
        with self.assertRaisesRegex(ValueError, "approved identity"):
            signing.validate_evidence(self.root)
        evidence = self.valid_evidence()
        evidence["source"]["service_workflow_ref"] = signing.CENTRAL_WORKFLOW.replace(
            signing.CENTRAL_WORKFLOW_SHA, "c" * 40)
        self.write_evidence(evidence)
        with self.assertRaisesRegex(ValueError, "approved identity"):
            signing.validate_evidence(self.root)

    def test_rejects_unmodified_bytes_and_non_x64_executables(self):
        (self.root / "signed" / signing.EXECUTABLE).write_bytes(self.original)
        identical = evidence_block(self.commit, self.original, self.original)
        self.write_evidence(identical)
        with self.assertRaisesRegex(ValueError, "unmodified"):
            signing.validate_evidence(self.root)
        intel = bytearray(make_pe(b"intel"))
        intel[68:70] = (0x014C).to_bytes(2, "little")
        (self.root / "signed" / signing.EXECUTABLE).write_bytes(intel)
        identical = evidence_block(self.commit, self.original, intel)
        self.write_evidence(identical)
        with self.assertRaisesRegex(ValueError, "x64 PE"):
            signing.validate_evidence(self.root)

    def test_rejects_wrong_publisher_or_roots(self):
        evidence = self.valid_evidence()
        evidence["files"][0]["signature"]["subject"] = "CN=Unexpected"
        self.write_evidence(evidence)
        with self.assertRaisesRegex(ValueError, "failed verification"):
            signing.validate_evidence(self.root)
        evidence = self.valid_evidence()
        evidence["files"][0]["signature"]["signer_root_sha256"] = "d" * 64
        self.write_evidence(evidence)
        with self.assertRaisesRegex(ValueError, "failed verification"):
            signing.validate_evidence(self.root)

    def test_rejects_tampered_bytes_and_symlinks(self):
        self.write_evidence(self.valid_evidence())
        (self.root / "signed" / signing.EXECUTABLE).write_bytes(make_pe(b"tampered"))
        with self.assertRaisesRegex(ValueError, "Signed bytes do not match"):
            signing.validate_evidence(self.root)
        (self.root / "signed" / signing.EXECUTABLE).unlink()
        (self.root / "signed" / signing.EXECUTABLE).symlink_to(
            self.root / "original" / signing.EXECUTABLE)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            signing.validate_evidence(self.root)


class VerifierMetadataTests(ArtifactFixture, unittest.TestCase):
    def expected(self):
        return {
            "run_id": "12345",
            "run_attempt": "2",
            "head_sha": self.commit,
            "artifact_id": "98765",
            "artifact_digest": "sha256:" + "2" * 64,
            "unsigned_artifact_id": "67890",
            "unsigned_artifact_digest": "sha256:" + "1" * 64,
        }

    def good_run(self):
        return {
            "id": 12345,
            "run_attempt": 2,
            "event": "workflow_dispatch",
            "path": ".github/workflows/windows-signing.yml",
            "head_branch": "main",
            "head_sha": self.commit,
            "repository": {"id": int(signing.REPOSITORY_ID)},
        }

    def good_artifact(self):
        return {
            "id": 98765,
            "expired": False,
            "name": "windows-signed-12345-2",
            "digest": "sha256:" + "2" * 64,
            "workflow_run": {
                "id": 12345,
                "head_sha": self.commit,
                "repository_id": int(signing.REPOSITORY_ID),
            },
        }

    def test_verifies_run_and_artifact_metadata(self):
        verifier._verify_run(self.good_run(), self.expected())
        verifier._verify_artifact_metadata(self.good_artifact(), self.expected())

    def test_rejects_non_allowlisted_or_non_manual_runs(self):
        run = self.good_run()
        run["path"] = ".github/workflows/other.yml"
        with self.assertRaisesRegex(ValueError, "allowlisted"):
            verifier._verify_run(run, self.expected())
        run = self.good_run()
        run["event"] = "push"
        with self.assertRaisesRegex(ValueError, "manual main signing run"):
            verifier._verify_run(run, self.expected())
        artifact = self.good_artifact()
        artifact["digest"] = "sha256:" + "3" * 64
        with self.assertRaisesRegex(ValueError, "metadata"):
            verifier._verify_artifact_metadata(artifact, self.expected())

    def environment(self):
        return {
            "GITHUB_RUN_ID": "12345",
            "GITHUB_RUN_ATTEMPT": "2",
            "GITHUB_SHA": self.commit,
            "SIGNED_ARTIFACT_ID": "98765",
            "SIGNED_ARTIFACT_DIGEST": "sha256:" + "2" * 64,
            "UNSIGNED_ARTIFACT_ID": "67890",
            "UNSIGNED_ARTIFACT_DIGEST": "sha256:" + "1" * 64,
            "GITHUB_REPOSITORY": signing.REPOSITORY,
            "GITHUB_WORKFLOW_REF": signing.CANARY_WORKFLOW_REF,
            "GH_TOKEN": "token",
            "GITHUB_API_URL": "https://api.github.com",
        }

    def test_main_verifies_run_artifact_and_signed_files(self):
        self.write_evidence(self.valid_evidence())
        with patch.dict(os.environ, self.environment(), clear=False), patch.object(
            verifier, "_get_json",
            side_effect=[self.good_run(), self.good_artifact()]
        ), patch.object(sys, "argv", ["verify_signed_windows_artifact.py", str(self.root)]):
            self.assertEqual(verifier.main(), 0)

    def test_main_fails_closed_when_github_api_lookup_fails(self):
        self.write_evidence(self.valid_evidence())
        with patch.dict(os.environ, self.environment(), clear=False), patch.object(
            verifier, "_get_json", side_effect=OSError("unreachable")
        ), patch.object(sys, "argv", ["verify_signed_windows_artifact.py", str(self.root)]):
            self.assertEqual(verifier.main(), 1)

    def test_main_requires_an_allowlisted_caller_workflow(self):
        self.write_evidence(self.valid_evidence())
        environment = self.environment()
        environment["GITHUB_WORKFLOW_REF"] = "miyako/Other/.github/workflows/x.yml@refs/heads/main"
        with patch.dict(os.environ, environment, clear=False), patch.object(
            sys, "argv", ["verify_signed_windows_artifact.py", str(self.root)]
        ):
            self.assertEqual(verifier.main(), 1)


def synthetic_repository(destination):
    root = Path(destination)
    (root / "cli").mkdir(parents=True)
    (root / "template.json").write_text(json.dumps(
        {"schema": 1, "initialized": True, "repository": "DisplayScale",
         "namespace": "DisplayScale", "cli": "display-scale",
         "language": "cpp", "version": "0.0.0", "feature_class": "Display"}),
        encoding="utf-8")
    (root / "package.json").write_text(json.dumps(
        {"name": "DisplayScale", "version": "0.0.0"}), encoding="utf-8")
    (root / "cli" / "main.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")
    return root


class StageCollectOverlayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = synthetic_repository(Path(self.temp.name).resolve() / "repo")
        self.build = self.root / "build" / "windows-x64"
        self.build.mkdir(parents=True)
        self.original = make_pe(b"unsigned")
        self.signed = make_pe(b"signed")
        (self.build / "display-scale.exe").write_bytes(self.original)
        from build_provenance import source_digest
        self.manifest = {
            "schema": 1, "target": "windows-x64",
            "source_sha256": source_digest(self.root), "commit": None,
            "binary_sha256": hashlib.sha256(self.original).hexdigest(),
            "execution": "passed", "toolchain": "synthetic",
            "test_helpers": {"display-scale-test-echo.exe": "0" * 64},
        }
        (self.build / "build-manifest.json").write_text(
            json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def central_artifact(self):
        artifact = Path(self.temp.name).resolve() / "central-artifact"
        (artifact / "original").mkdir(parents=True)
        (artifact / "signed").mkdir()
        (artifact / "original" / signing.EXECUTABLE).write_bytes(self.original)
        (artifact / "signed" / signing.EXECUTABLE).write_bytes(self.signed)
        (artifact / "evidence.json").write_text(json.dumps(
            evidence_block("a" * 40, self.original, self.signed), ensure_ascii=False),
            encoding="utf-8")
        return artifact

    def test_stage_verifies_provenance_and_stages_only_the_executable(self):
        staging = Path(self.temp.name).resolve() / "unsigned"
        staged, binary_sha256 = signing.stage_unsigned(self.build, staging, root=self.root)
        self.assertEqual(binary_sha256, self.manifest["binary_sha256"])
        self.assertEqual(sorted(path.name for path in staging.iterdir()),
                         ["display-scale.exe"])
        self.assertEqual(staged.read_bytes(), self.original)

    def test_stage_rejects_preexisting_evidence_and_untested_builds(self):
        staging = Path(self.temp.name).resolve() / "unsigned"
        (self.build / "display-scale.exe.signing-evidence.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "must not already contain signing evidence"):
            signing.stage_unsigned(self.build, staging, root=self.root)
        (self.build / "display-scale.exe.signing-evidence.json").unlink()
        manifest = dict(self.manifest, execution="not_run")
        (self.build / "build-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "smoke tests"):
            signing.stage_unsigned(self.build, staging, root=self.root)

    def test_collect_and_overlay_round_trip(self):
        staging = Path(self.temp.name).resolve() / "staging"
        staged_exe, staged_evidence, original, signed = signing.collect_signed(
            self.central_artifact(), staging,
            expected_original_sha256=self.manifest["binary_sha256"],
            build_manifest=self.build / "build-manifest.json")
        self.assertEqual(sorted(path.name for path in staging.iterdir()),
                         ["build-manifest.json", "display-scale.exe",
                          "display-scale.exe.signing-evidence.json"])
        self.assertEqual(staged_exe.read_bytes(), self.signed)
        self.assertEqual(original, self.manifest["binary_sha256"])
        manifest, evidence = signing.validate_signed_overlay(
            self.root, "windows-x64", staged_exe)
        self.assertEqual(evidence["files"][0]["signed_sha256"], signed)

    def test_overlay_rejects_replaced_signed_bytes(self):
        staging = Path(self.temp.name).resolve() / "staging"
        signing.collect_signed(self.central_artifact(), staging,
                               expected_original_sha256=self.manifest["binary_sha256"],
                               build_manifest=self.build / "build-manifest.json")
        (staging / "display-scale.exe").write_bytes(make_pe(b"replaced"))
        with self.assertRaisesRegex(ValueError, "bytes do not match the evidence digest"):
            signing.validate_signed_overlay(self.root, "windows-x64",
                                            staging / "display-scale.exe")

    def test_overlay_requires_the_evidence_file(self):
        staging = Path(self.temp.name).resolve() / "staging"
        signing.collect_signed(self.central_artifact(), staging,
                               expected_original_sha256=self.manifest["binary_sha256"],
                               build_manifest=self.build / "build-manifest.json")
        (staging / "display-scale.exe.signing-evidence.json").unlink()
        with self.assertRaisesRegex(ValueError, "signing-evidence.json"):
            signing.validate_signed_overlay(self.root, "windows-x64",
                                            staging / "display-scale.exe")


class VerifyShippedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original = make_pe(b"unsigned")
        self.signed = make_pe(b"signed")
        self.evidence = evidence_block("a" * 40, self.original, self.signed)

    def tearDown(self):
        self.temp.cleanup()

    def write_zip(self, executable_bytes):
        archive_path = Path(self.temp.name) / "DisplayScale.zip"
        prefix = "DisplayScale.4dbase/Contents/Resources/bin/Windows/"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr(prefix + "display-scale.exe", executable_bytes)
            archive.writestr(prefix + "display-scale.exe.signing-evidence.json",
                             json.dumps(self.evidence, ensure_ascii=False))
        return archive_path

    def stub_config(self):
        return patch.object(signing, "load_config",
                            return_value={"repository": "DisplayScale",
                                          "cli": "display-scale"})

    def test_verifies_the_shipped_signed_bytes(self):
        archive = self.write_zip(self.signed)
        with self.stub_config():
            evidence = signing.verify_shipped(archive, root=Path(self.temp.name),
                                              expected_commit="a" * 40)
        self.assertEqual(evidence["files"][0]["signed_sha256"],
                         hashlib.sha256(self.signed).hexdigest())

    def test_rejects_shipped_bytes_that_differ_from_the_evidence(self):
        archive = self.write_zip(make_pe(b"replaced"))
        with self.stub_config():
            with self.assertRaisesRegex(ValueError, "not the evidenced signed bytes"):
                signing.verify_shipped(archive, root=Path(self.temp.name))

    def test_requires_the_evidence_member(self):
        archive_path = Path(self.temp.name) / "DisplayScale.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("DisplayScale.4dbase/Contents/Resources/bin/Windows/display-scale.exe",
                             self.signed)
        with self.stub_config():
            with self.assertRaisesRegex(ValueError, "does not contain the signed"):
                signing.verify_shipped(archive_path, root=Path(self.temp.name))

    def test_native_authenticode_requires_a_windows_host(self):
        if sys.platform == "win32":
            self.skipTest("native Authenticode is the real path on this host")
        with self.assertRaisesRegex(ValueError, "requires a Windows host"):
            signing.native_authenticode(self.signed)

    def native_result(self, stdout, returncode=0):
        import subprocess
        result = subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")
        return (patch.object(signing.sys, "platform", "win32"),
                patch("subprocess.run", return_value=result))

    def test_native_authenticode_decodes_a_non_ascii_publisher_subject(self):
        import base64
        encoded = base64.b64encode(signing.PUBLISHER_SUBJECT.encode("utf-8")).decode("ascii")
        platform, run = self.native_result(encoded + "\r\n")
        with platform, run as mocked:
            self.assertEqual(signing.native_authenticode(self.signed), signing.PUBLISHER_SUBJECT)
        self.assertEqual(mocked.call_args.kwargs["encoding"], "utf-8")

    def test_native_authenticode_rejects_malformed_or_foreign_subjects(self):
        import base64
        for stdout in ("not base64!", None,
                       base64.b64encode("CN=Someone Else".encode("utf-8")).decode("ascii")):
            platform, run = self.native_result(stdout)
            with platform, run, self.assertRaisesRegex(ValueError, "subject"):
                signing.native_authenticode(self.signed)


if __name__ == "__main__":
    unittest.main()
