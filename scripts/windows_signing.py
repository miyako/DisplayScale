"""Central Windows Authenticode signing contract for the bundled CLI.

The Windows CLI is built from source on a native Windows runner and signed
through the pinned reusable workflow
``miyako/4d-windows-signing/.github/workflows/sign-windows.yml`` (Azure
Trusted Signing, publisher ``fourD-japan``/``fourD-public``).  This module
holds the identity constants and the fail-closed validation that binds the
signed bytes to the provenance-verified native build through the central
service's ``evidence.json``:

* ``evidence.files[0].original_sha256`` equals ``build-manifest.json``'s
  ``binary_sha256`` (the exact unsigned build output),
* ``evidence.files[0].signed_sha256`` equals the SHA-256 of the bytes that
  are shipped,
* the evidence identifies this repository, the exact caller workflow ref,
  the pinned central service revision and the central policy revision.

No signing secret is ever stored or needed in this repository.
"""
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

# Destination identity (exact GitHub owner/name and numeric IDs).
REPOSITORY = "miyako/DisplayScale"
REPOSITORY_ID = "1446682181"
OWNER_ID = "1725068"

# Caller workflows allowlisted by the central policy (workflow_dispatch on
# refs/heads/main only).  The canary validates enrollment without a release;
# Publish signs the exact CLI that the final release ZIP ships.
CANARY_WORKFLOW_REF = (
    "miyako/DisplayScale/.github/workflows/windows-signing.yml@refs/heads/main"
)
PUBLISH_WORKFLOW_REF = (
    "miyako/DisplayScale/.github/workflows/publish.yml@refs/heads/main"
)
CALLER_WORKFLOW_REFS = (CANARY_WORKFLOW_REF, PUBLISH_WORKFLOW_REF)

# Pinned central reusable workflow revision (immutable commit SHA) and policy.
CENTRAL_WORKFLOW_SHA = "64b109de5473650452815bffe045dc2006abfaf4"
CENTRAL_WORKFLOW = (
    "miyako/4d-windows-signing/.github/workflows/sign-windows.yml@"
    + CENTRAL_WORKFLOW_SHA
)
CENTRAL_POLICY_REF = "miyako/4d-windows-signing@refs/heads/main"

# Central Trusted Signing publisher identity (policy/signing-policy.json).
PUBLISHER_SUBJECT = (
    "CN=株式会社フォーディー・ジャパン, O=株式会社フォーディー・ジャパン, "
    "L=渋谷区, S=Tokyo-to, C=JP"
)
PROFILE_EKU = "1.3.6.1.4.1.311.97.463203905.194164305.189419576.777365369"
SIGNER_ROOT_SHA256 = "5367f20c7ade0e2bca790915056d086b720c33c1fa2a2661acf787e3292e1270"
TIMESTAMP_ROOT_SHA256 = SIGNER_ROOT_SHA256

# The exact PE file approved by the central policy entry for this repository.
EXECUTABLE = "display-scale.exe"

EVIDENCE_SCHEMA = 1
EVIDENCE_SUFFIX = ".signing-evidence.json"
MANIFEST_NAME = "build-manifest.json"


def artifact_layout(executable=EXECUTABLE):
    """Exact file set of a central signed artifact download."""
    return {
        "evidence.json",
        "original/" + executable,
        "signed/" + executable,
    }


def normalize_digest(value):
    """Normalize an upload-artifact/evidence SHA-256 (``sha256:`` prefix optional)."""
    match = re.fullmatch(r"(?:sha256:)?([0-9a-fA-F]{64})", str(value or ""))
    if match is None:
        raise ValueError("SHA-256 digest is missing or malformed")
    return match.group(1).lower()


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def is_pe(data):
    """Minimal PE32+ x64 header check; never executes the file."""
    if len(data) < 64 or data[:2] != b"MZ":
        return False
    offset = int.from_bytes(data[0x3C:0x40], "little")
    if offset + 26 > len(data) or data[offset:offset + 4] != b"PE\0\0":
        return False
    machine = int.from_bytes(data[offset + 4:offset + 6], "little")
    optional_magic = int.from_bytes(data[offset + 24:offset + 26], "little")
    return machine == 0x8664 and optional_magic == 0x20B


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_source(source, *, expected_commit=None, expected_unsigned_artifact=None):
    """Validate the central evidence ``source`` identity block."""
    _require(isinstance(source, dict), "Central evidence source metadata is malformed")
    refs = {CANARY_WORKFLOW_REF, PUBLISH_WORKFLOW_REF}
    checks = (
        (source.get("repository") == REPOSITORY, "evidence repository"),
        (str(source.get("repository_id")) == REPOSITORY_ID, "evidence repository id"),
        (str(source.get("owner_id")) == OWNER_ID, "evidence owner id"),
        (source.get("workflow_ref") in refs, "evidence caller workflow ref"),
        (source.get("service_workflow_ref") == CENTRAL_WORKFLOW,
         "evidence central service workflow ref"),
        (source.get("ref") == "refs/heads/main", "evidence ref"),
        (source.get("event") == "workflow_dispatch", "evidence event"),
        (re.fullmatch(r"[0-9a-f]{40}", str(source.get("commit", ""))) is not None,
         "evidence commit"),
        (re.fullmatch(r"[0-9]*", str(source.get("run_id", ""))) is not None,
         "evidence run id"),
        (re.fullmatch(r"[0-9]*", str(source.get("run_attempt", ""))) is not None,
         "evidence run attempt"),
        (re.fullmatch(r"[1-9][0-9]*", str(source.get("artifact_id", ""))) is not None,
         "evidence artifact id"),
        (re.fullmatch(r"[0-9a-fA-F]{64}", str(source.get("artifact_sha256", ""))) is not None,
         "evidence unsigned artifact digest"),
        (source.get("policy_ref") == CENTRAL_POLICY_REF, "evidence policy ref"),
        (re.fullmatch(r"[0-9a-f]{40}", str(source.get("policy_sha", ""))) is not None,
         "evidence policy sha"),
    )
    failed = [label for condition, label in checks if not condition]
    if failed:
        raise ValueError("Central evidence does not bind the approved identity: "
                         + ", ".join(failed))
    if expected_unsigned_artifact is not None:
        artifact_id, artifact_digest = expected_unsigned_artifact
        if (str(source.get("artifact_id")) != str(artifact_id)
                or normalize_digest(source.get("artifact_sha256"))
                != normalize_digest(artifact_digest)):
            raise ValueError("Central evidence does not bind the unsigned artifact "
                             "uploaded in this run")
    if expected_commit is not None and source.get("commit") != expected_commit:
        raise ValueError("Central evidence commit does not match the built revision")
    return source


def validate_signature(signature):
    """Validate the central per-file Authenticode attestation block."""
    _require(isinstance(signature, dict), "Central PE signature evidence is malformed")
    checks = (
        signature.get("valid") is True,
        signature.get("timestamped") is True,
        signature.get("subject") == PUBLISHER_SUBJECT,
        signature.get("profile_eku") == PROFILE_EKU,
        str(signature.get("signer_root_sha256", "")).lower() == SIGNER_ROOT_SHA256,
        str(signature.get("timestamp_root_sha256", "")).lower() == TIMESTAMP_ROOT_SHA256,
    )
    if not all(checks):
        raise ValueError("Central Authenticode evidence failed verification")


def validate_evidence(root, *, executable=EXECUTABLE, expected_original_sha256=None,
                      expected_commit=None, expected_unsigned_artifact=None):
    """Validate a downloaded central signed artifact directory, fail closed.

    Checks the exact artifact layout, the evidence identity, the
    original/signed byte digests against the actual files, PE headers and the
    signature attestation.  Returns the parsed evidence object.
    """
    root = Path(root)
    _require(root.is_dir(), "Signed artifact download directory is missing")
    paths = list(root.rglob("*"))
    _require(not any(path.is_symlink() for path in paths),
             "Signed artifact contains a symbolic link")
    actual = {path.relative_to(root).as_posix() for path in paths if path.is_file()}
    _require(actual == artifact_layout(executable),
             f"Signed artifact has an unexpected file layout: {sorted(actual)}")

    try:
        evidence = json.loads((root / "evidence.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Central evidence is unreadable: {error}") from error
    _require(isinstance(evidence, dict), "Central evidence is malformed")
    _require(evidence.get("schema_version") == EVIDENCE_SCHEMA,
             "Central evidence schema version is unsupported")
    validate_source(evidence.get("source") or {},
                    expected_commit=expected_commit,
                    expected_unsigned_artifact=expected_unsigned_artifact)

    files = evidence.get("files")
    _require(isinstance(files, list) and len(files) == 1,
             "Central evidence does not contain exactly one approved PE file")
    item = files[0]
    _require(isinstance(item, dict), "Central PE evidence entry is malformed")
    _require(item.get("path") == executable,
             "Central evidence names an unexpected executable")

    original = (root / "original") / executable
    signed = (root / "signed") / executable
    original_bytes = original.read_bytes()
    signed_bytes = signed.read_bytes()
    original_hash = hashlib.sha256(original_bytes).hexdigest()
    signed_hash = hashlib.sha256(signed_bytes).hexdigest()
    if expected_original_sha256 is not None:
        _require(normalize_digest(item.get("original_sha256"))
                 == normalize_digest(expected_original_sha256),
                 "Central evidence does not bind the expected unsigned build bytes")
    _require(normalize_digest(item.get("original_sha256")) == original_hash,
             "Preserved original bytes do not match the evidence digest")
    _require(normalize_digest(item.get("signed_sha256")) == signed_hash,
             "Signed bytes do not match the evidence digest")
    _require(original_hash != signed_hash,
             "Central evidence describes unmodified (unsigned) bytes")
    _require(is_pe(original_bytes) and is_pe(signed_bytes),
             "Signed or original bytes are not a Windows x64 PE executable")
    validate_signature(item.get("signature") or {})
    return evidence


def read_build_manifest(exe_path):
    """Load and structurally check the unsigned native build manifest."""
    manifest_path = Path(exe_path).with_name(MANIFEST_NAME)
    _require(manifest_path.is_file() and not manifest_path.is_symlink(),
             f"missing {MANIFEST_NAME} beside {Path(exe_path).name}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    _require(isinstance(manifest, dict) and manifest.get("schema") == 1,
             "build manifest is malformed")
    _require(manifest.get("binary_sha256") == normalize_digest(manifest.get("binary_sha256")),
             "build manifest binary digest is malformed")
    return manifest


def validate_signed_overlay(root, target, exe_path, *, cli=EXECUTABLE,
                            source_digest=None, commit=None):
    """Validate that ``exe_path`` is the central-signed form of a proven build.

    ``root`` is the repository root (for source-digest/commit binding when
    supplied).  Returns ``(manifest, evidence)``.
    """
    from build_provenance import commit as provenance_commit, source_digest as provenance_source

    exe_path = Path(exe_path)
    _require(target == "windows-x64", "Windows Authenticode applies to windows-x64 only")
    _require(exe_path.name == cli, "unexpected Windows executable name")
    manifest = read_build_manifest(exe_path)
    _require(manifest.get("target") == target,
             "build manifest target mismatch: " + target)
    _require(manifest.get("execution") == "passed",
             "production resources require native CLI execution")
    if source_digest is not None:
        _require(manifest.get("source_sha256") == source_digest,
                 "stale or mixed-source CLI build manifest: " + target)
    if commit is None:
        commit = provenance_commit(root)
    if commit is not None:
        _require(manifest.get("commit") == commit,
                 "stale or mixed-source CLI build manifest: " + target)
    evidence_path = exe_path.with_name(exe_path.name + EVIDENCE_SUFFIX)
    _require(evidence_path.is_file() and not evidence_path.is_symlink(),
             f"missing {evidence_path.name} for the signed Windows executable")
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    _require(isinstance(evidence, dict)
             and evidence.get("schema_version") == EVIDENCE_SCHEMA,
             "signing evidence is malformed")
    # The evidence commit is the signing run's dispatch head, which precedes the
    # release version commit bound by the manifest; only identity is checked here.
    validate_source(evidence.get("source") or {})
    files = evidence.get("files")
    _require(isinstance(files, list) and len(files) == 1,
             "signing evidence does not contain exactly one approved PE file")
    item = files[0]
    _require(isinstance(item, dict) and item.get("path") == exe_path.name,
             "signing evidence names an unexpected executable")
    _require(normalize_digest(item.get("original_sha256"))
             == normalize_digest(manifest.get("binary_sha256")),
             "signing evidence does not bind the proven unsigned build output")
    _require(normalize_digest(item.get("signed_sha256")) == sha256_file(exe_path),
             "signed executable bytes do not match the evidence digest")
    validate_signature(item.get("signature") or {})
    return manifest, evidence


def load_config(root, **kwargs):
    """Load the repository configuration through ci_config (lazy import)."""
    import ci_config
    return ci_config.load_config(root, **kwargs)


def stage_unsigned(source_dir, output_dir, *, root, cli=EXECUTABLE):
    """Stage the exact proven unsigned Windows CLI for the central service.

    ``source_dir`` holds the native CI artifact (executable plus
    ``build-manifest.json``).  Only the policy-approved executable is staged.
    Returns the staged path and the manifest binary digest.
    """
    from build_provenance import verify

    source_dir = Path(source_dir)
    output_dir = Path(output_dir)
    exe_path = source_dir / cli
    _require(exe_path.is_file() and not exe_path.is_symlink(),
             f"native Windows CLI artifact is missing: {exe_path}")
    manifest = verify(root, "windows-x64", exe_path)
    _require(manifest.get("execution") == "passed",
             "the native Windows CLI must pass its smoke tests before signing")
    _require((source_dir / (cli + EVIDENCE_SUFFIX)).exists() is False,
             "the unsigned artifact must not already contain signing evidence")
    output_dir.mkdir(parents=True, exist_ok=True)
    staged = output_dir / cli
    shutil.copyfile(exe_path, staged)
    return staged, manifest["binary_sha256"]


def collect_signed(signed_artifact_dir, output_dir, *, cli=EXECUTABLE,
                   expected_original_sha256=None, build_manifest=None):
    """Stage the release-ready signed payload from a verified central artifact.

    Output layout: ``<cli>`` (signed bytes), ``build-manifest.json`` (the
    untouched unsigned provenance manifest, when supplied) and
    ``<cli>.signing-evidence.json`` (the central evidence).  Returns the
    collected paths.
    """
    signed_artifact_dir = Path(signed_artifact_dir)
    output_dir = Path(output_dir)
    evidence = validate_evidence(signed_artifact_dir, executable=cli,
                                 expected_original_sha256=expected_original_sha256)
    item = evidence["files"][0]
    output_dir.mkdir(parents=True, exist_ok=True)
    staged_exe = output_dir / cli
    staged_evidence = output_dir / (cli + EVIDENCE_SUFFIX)
    shutil.copyfile(signed_artifact_dir / "signed" / cli, staged_exe)
    shutil.copyfile(signed_artifact_dir / "evidence.json", staged_evidence)
    if build_manifest is not None:
        manifest_path = Path(build_manifest)
        _require(manifest_path.is_file() and not manifest_path.is_symlink()
                 and manifest_path.name == MANIFEST_NAME,
                 f"a regular {MANIFEST_NAME} file is required")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        _require(isinstance(manifest, dict) and manifest.get("schema") == 1,
                 "build manifest is malformed")
        _require(normalize_digest(manifest.get("binary_sha256"))
                 == normalize_digest(item["original_sha256"]),
                 "the unsigned build manifest does not bind the evidenced original bytes")
        shutil.copyfile(manifest_path, output_dir / MANIFEST_NAME)
    return staged_exe, staged_evidence, item["original_sha256"], item["signed_sha256"]


def cli_executable(config):
    """The policy-approved Windows executable name for this configuration."""
    name = config["cli"] + ".exe"
    if name != EXECUTABLE:
        raise ValueError("central signing policy approves exactly " + EXECUTABLE)
    return name


def verify_shipped(zip_path, *, root, expected_commit=None):
    """Verify the signed Windows executable shipped inside the final ZIP.

    Validates the component's central evidence identity, binds the shipped
    bytes to the evidenced ``signed_sha256`` and, on Windows, natively checks
    the Authenticode signature (Valid status, RFC 3161 timestamp and the
    approved publisher subject).  Returns the evidence object.
    """
    import zipfile

    config = load_config(root, initialized=True)
    executable = cli_executable(config)
    prefix = config["repository"] + ".4dbase/Contents/"
    exe_member = prefix + "Resources/bin/Windows/" + executable
    evidence_member = exe_member + EVIDENCE_SUFFIX
    zip_path = Path(zip_path)
    _require(zip_path.is_file() and not zip_path.is_symlink(),
             "a regular component ZIP is required")
    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = set(archive.namelist())
            _require(exe_member in names and evidence_member in names,
                     "the component ZIP does not contain the signed Windows executable "
                     "and its signing evidence")
            exe_bytes = archive.read(exe_member)
            evidence_bytes = archive.read(evidence_member)
    except zipfile.BadZipFile as error:
        raise ValueError(f"component ZIP is unreadable: {error}") from error
    try:
        evidence = json.loads(evidence_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"component signing evidence is unreadable: {error}") from error
    _require(isinstance(evidence, dict)
             and evidence.get("schema_version") == EVIDENCE_SCHEMA,
             "component signing evidence is malformed")
    validate_source(evidence.get("source") or {}, expected_commit=expected_commit)
    files = evidence.get("files")
    _require(isinstance(files, list) and len(files) == 1,
             "component signing evidence does not contain exactly one approved PE file")
    item = files[0]
    _require(isinstance(item, dict) and item.get("path") == executable,
             "component signing evidence names an unexpected executable")
    _require(normalize_digest(item.get("signed_sha256"))
             == hashlib.sha256(exe_bytes).hexdigest(),
             "the shipped Windows executable is not the evidenced signed bytes")
    _require(is_pe(exe_bytes), "the shipped Windows executable is not an x64 PE")
    validate_signature(item.get("signature") or {})
    if sys.platform == "win32":
        native_authenticode(exe_bytes)
    return evidence


def native_authenticode(exe_bytes):
    """Native Windows Authenticode gate (Windows hosts only): Valid + timestamp + publisher."""
    import subprocess
    import tempfile
    if sys.platform != "win32":
        raise ValueError("native Authenticode verification requires a Windows host")
    handle, path = tempfile.mkstemp(suffix=".exe")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(exe_bytes)
        script = (
            "$signature = Get-AuthenticodeSignature -LiteralPath $env:SIGNATURE_TARGET\n"
            "if ($signature.Status -cne 'Valid') { exit 1 }\n"
            "if ($null -eq $signature.TimeStamperCertificate) { exit 2 }\n"
            "if ($signature.SignerCertificate.Subject -cne $env:SIGNATURE_SUBJECT) { exit 3 }\n"
            # The publisher subject is not ASCII; emit its UTF-8 bytes as Base64
            # so the result does not depend on the console code page.
            "$subject = [System.Text.Encoding]::UTF8.GetBytes($signature.SignerCertificate.Subject)\n"
            "Write-Output ([System.Convert]::ToBase64String($subject))\n"
        )
        environment = dict(os.environ,
                           SIGNATURE_TARGET=path,
                           SIGNATURE_SUBJECT=PUBLISHER_SUBJECT)
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            env=environment, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120)
        if result.returncode == 1:
            raise ValueError("shipped Windows executable has no valid Authenticode signature")
        if result.returncode == 2:
            raise ValueError("shipped Windows executable has no RFC 3161 timestamp")
        if result.returncode == 3:
            raise ValueError("shipped Windows executable was not signed by the approved publisher")
        if result.returncode != 0:
            raise ValueError("native Authenticode verification failed: " + result.stderr.strip())
        try:
            subject = base64.b64decode((result.stdout or "").strip(),
                                       validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            raise ValueError("native Authenticode verification returned a malformed subject")
        if subject != PUBLISHER_SUBJECT:
            raise ValueError("shipped Windows executable publisher subject mismatch")
        return subject
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def main(argv=None):
    """CLI entry point for the workflow staging steps."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    subparsers = parser.add_subparsers(dest="command", required=True)

    stage = subparsers.add_parser("stage", help="stage the proven unsigned Windows CLI")
    stage.add_argument("--source", required=True, help="native CI artifact directory")
    stage.add_argument("--output", required=True, help="unsigned staging directory")

    collect = subparsers.add_parser(
        "collect", help="stage the verified signed payload for release assembly")
    collect.add_argument("--signed-artifact", required=True,
                         help="downloaded central signed artifact directory")
    collect.add_argument("--output", required=True, help="staging output directory")
    collect.add_argument("--expected-original-sha256",
                         help="required evidence original digest")
    collect.add_argument("--build-manifest",
                         help="unsigned build-manifest.json to bind and stage")

    overlay = subparsers.add_parser(
        "verify-overlay", help="validate a signed executable overlay in place")
    overlay.add_argument("--root", default=".")
    overlay.add_argument("--target", default="windows-x64")
    overlay.add_argument("--executable", required=True)

    shipped = subparsers.add_parser(
        "verify-shipped", help="verify the signed executable inside a final component ZIP")
    shipped.add_argument("--root", default=".")
    shipped.add_argument("--zip", required=True)
    shipped.add_argument("--expected-commit", help="release commit the evidence must bind")

    args = parser.parse_args(argv)
    root = Path.cwd()
    if args.command == "stage":
        staged, binary_sha256 = stage_unsigned(args.source, args.output, root=root)
        print(f"staged={staged} sha256={binary_sha256}")
        return 0
    if args.command == "collect":
        staged_exe, staged_evidence, original, signed = collect_signed(
            args.signed_artifact, args.output,
            expected_original_sha256=args.expected_original_sha256,
            build_manifest=args.build_manifest)
        print(f"executable={staged_exe} evidence={staged_evidence} "
              f"original_sha256={original} signed_sha256={signed}")
        return 0
    if args.command == "verify-overlay":
        config = load_config(args.root, initialized=True)
        validate_signed_overlay(args.root, args.target, args.executable,
                                cli=cli_executable(config),
                                source_digest=provenance_source_digest(args.root))
        print("verified signed Windows executable overlay")
        return 0
    if args.command == "verify-shipped":
        verify_shipped(args.zip, root=args.root, expected_commit=args.expected_commit)
        print("verified signed Windows executable shipped in the component ZIP")
        return 0
    return 2


def provenance_source_digest(root):
    from build_provenance import source_digest
    return source_digest(root)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)
