#!/usr/bin/env python3
"""Verify the exact central Windows signing artifact before packaging or release.

Extends the pure evidence validation in ``windows_signing`` with GitHub run and
artifact metadata checks: the current workflow run must be a manual main run of
an allowlisted caller workflow, and the signed artifact must be the digest-bound
``windows-signed-<run_id>-<run_attempt>`` output of the reusable central
workflow in this same run.  Fails closed on any mismatch.
"""
import json
import os
import sys
import urllib.request

import windows_signing as signing


def _get_json(api_url, token, endpoint):
    request = urllib.request.Request(
        api_url.rstrip("/") + endpoint,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def _caller_path(ref):
    """GitHub run metadata reports the workflow path relative to the repository."""
    ref = ref.split("@", 1)[0]
    parts = ref.split("/")
    return "/".join(parts[2:]) if len(parts) > 2 else ref


def _verify_run(run, expected):
    if not isinstance(run, dict) or not isinstance(run.get("repository"), dict):
        raise ValueError("GitHub run metadata is malformed")
    path = run.get("path")
    if path not in {_caller_path(ref) for ref in signing.CALLER_WORKFLOW_REFS}:
        raise ValueError("Current run is not an allowlisted manual main signing run")
    if (
        str(run.get("id")) != expected["run_id"]
        or run.get("run_attempt") != int(expected["run_attempt"])
        or run.get("event") != "workflow_dispatch"
        or run.get("head_branch") != "main"
        or run.get("head_sha") != expected["head_sha"]
        or str((run.get("repository") or {}).get("id")) != signing.REPOSITORY_ID
    ):
        raise ValueError("Current run is not the expected manual main signing run")


def _verify_artifact_metadata(artifact, expected):
    if not isinstance(artifact, dict) or not isinstance(artifact.get("workflow_run"), dict):
        raise ValueError("Signed artifact metadata is malformed")
    workflow_run = artifact.get("workflow_run") or {}
    expected_name = f"windows-signed-{expected['run_id']}-{expected['run_attempt']}"
    if (
        str(artifact.get("id")) != expected["artifact_id"]
        or artifact.get("expired")
        or artifact.get("name") != expected_name
        or signing.normalize_digest(artifact.get("digest"))
        != signing.normalize_digest(expected["artifact_digest"])
        or str(workflow_run.get("id")) != expected["run_id"]
        or workflow_run.get("head_sha") != expected["head_sha"]
        or str(workflow_run.get("repository_id")) != signing.REPOSITORY_ID
    ):
        raise ValueError(
            "Signed artifact metadata does not match this run and reusable-workflow output")


def required_environment():
    return (
        "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA",
        "SIGNED_ARTIFACT_ID", "SIGNED_ARTIFACT_DIGEST",
        "UNSIGNED_ARTIFACT_ID", "UNSIGNED_ARTIFACT_DIGEST",
        "GH_TOKEN", "GITHUB_API_URL",
    )


def main(argv=None):
    try:
        argv = list(sys.argv[1:] if argv is None else argv)
        if len(argv) != 1:
            raise ValueError("usage: verify_signed_windows_artifact.py <artifact-dir>")
        expected = {
            "run_id": os.environ["GITHUB_RUN_ID"],
            "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
            "head_sha": os.environ["GITHUB_SHA"],
            "artifact_id": os.environ["SIGNED_ARTIFACT_ID"],
            "artifact_digest": os.environ["SIGNED_ARTIFACT_DIGEST"],
            "unsigned_artifact_id": os.environ["UNSIGNED_ARTIFACT_ID"],
            "unsigned_artifact_digest": os.environ["UNSIGNED_ARTIFACT_DIGEST"],
        }
        if os.environ.get("GITHUB_REPOSITORY") != signing.REPOSITORY:
            raise ValueError("Workflow is running in an unexpected repository")
        workflow_ref = os.environ.get("GITHUB_WORKFLOW_REF")
        if workflow_ref not in signing.CALLER_WORKFLOW_REFS:
            raise ValueError("Workflow is not running from an allowlisted main workflow")
        token = os.environ["GH_TOKEN"]
        api_url = os.environ["GITHUB_API_URL"]
        run = _get_json(api_url, token,
                        f"/repos/{signing.REPOSITORY}/actions/runs/{expected['run_id']}")
        _verify_run(run, expected)
        artifact = _get_json(api_url, token,
                             f"/repos/{signing.REPOSITORY}/actions/artifacts/{expected['artifact_id']}")
        _verify_artifact_metadata(artifact, expected)
        expected_original = os.environ.get("EXPECTED_ORIGINAL_SHA256")
        evidence = signing.validate_evidence(
            argv[0],
            executable=signing.EXECUTABLE,
            expected_original_sha256=expected_original,
            expected_commit=expected["head_sha"],
            expected_unsigned_artifact=(expected["unsigned_artifact_id"],
                                        expected["unsigned_artifact_digest"]),
        )
        item = evidence["files"][0]
        print(
            "Verified signed Windows executable:",
            f"sha256={item['signed_sha256']}",
            f"publisher={item['signature']['subject']}",
            f"policy={evidence['source']['policy_sha']}",
        )
    except (KeyError, OSError, ValueError, json.JSONDecodeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
