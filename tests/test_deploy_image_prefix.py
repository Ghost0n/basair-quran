"""deploy/server/deploy.sh: each release's images are pulled from the address they
were published at (QBASAIR_IMAGE_PREFIX), kept per release in .deploy/prefix.<sha>.

A container package belongs to an account. If the repository moves from its
owner's personal account to an organization, new releases are published under
ghcr.io/<organization>/basair-quran while the earlier ones stay under
ghcr.io/ghost0n/basair-quran: a rollback across the move must still find them.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from tests.test_deploy_ready import function

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="a server script: bash, as on the VPS and in CI",
)

OLD = "ghcr.io/ghost0n/basair-quran"
NEW = "ghcr.io/basair-org/basair-quran"
CURRENT = "1111111111111111111111111111111111111111"
PREVIOUS = "2222222222222222222222222222222222222222"
TAG = "3333333333333333333333333333333333333333"


def run(tmp_path, body: str, *, env_line: str = f"QBASAIR_IMAGE_PREFIX={OLD}", prefix: str = "", tag: str = TAG):
    state = tmp_path / ".deploy"
    state.mkdir(exist_ok=True)
    env_file = tmp_path / ".env.production"
    env_file.write_text(env_line + "\n", encoding="utf-8")
    script = (
        "set -euo pipefail\n"
        f"STATE_DIR='{state}'\nENV_FILE='{env_file}'\nDEFAULT_PREFIX='{OLD}'\n"
        f"CURRENT='{CURRENT}'\nPREVIOUS='{PREVIOUS}'\nTAG='{tag}'\nPREFIX='{prefix}'\n"
        + function("env_value")
        + function("env_bare")
        + function("env_prefix")
        + function("release_prefix")
        + function("record_prefixes")
        + function("prune_images")
        + body
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=tmp_path)


def test_releases_from_before_the_move_keep_their_address(tmp_path):
    done = run(
        tmp_path,
        f"record_prefixes\nrelease_prefix {CURRENT}\nrelease_prefix {PREVIOUS}\nrelease_prefix {TAG}\n",
        prefix=NEW,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [OLD, OLD, NEW]


def test_without_prefix_a_new_release_takes_the_env_files_address(tmp_path):
    done = run(tmp_path, f"record_prefixes\nrelease_prefix {TAG}\n", env_line=f"QBASAIR_IMAGE_PREFIX='{NEW}'")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == NEW

    unset = run(tmp_path, f"rm -f {tmp_path}/.deploy/prefix.*\nrecord_prefixes\nrelease_prefix {TAG}\n", env_line="")
    assert unset.stdout.strip() == OLD


def test_a_redeploy_without_prefix_keeps_the_recorded_address(tmp_path):
    (tmp_path / ".deploy").mkdir()
    (tmp_path / ".deploy" / f"prefix.{TAG}").write_text(OLD + "\n", encoding="utf-8")
    done = run(tmp_path, f"record_prefixes\nrelease_prefix {TAG}\n", env_line=f"QBASAIR_IMAGE_PREFIX={NEW}")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == OLD


def test_old_images_are_pruned_under_both_addresses_and_their_records_forgotten(tmp_path):
    images = "\n".join(
        [
            f"{OLD}-api:{CURRENT}",
            f"{OLD}-api:{PREVIOUS}",
            f"{OLD}-web:latest",
            f"{NEW}-api:{TAG}",
            f"{NEW}-api:4444444",
            "postgres:17",
        ]
    )
    # A stand-in docker on PATH (xargs runs a program, not a shell function).
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "images").write_text(images + "\n", encoding="utf-8")
    fake = bin_dir / "docker"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"if [[ $1 == image && $2 == ls ]]; then cat '{tmp_path}/images'; else shift 2; echo \"removed $*\" >> '{tmp_path}/removed'; fi\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    body = (
        f"PATH='{bin_dir}':$PATH\nrecord_prefixes\nprintf '%s\\n' '{NEW}' > .deploy/prefix.4444444\n"
        f"prune_images {TAG} {CURRENT}\ncat removed\nls .deploy\n"
    )
    done = run(tmp_path, body, prefix=NEW)
    assert done.returncode == 0, done.stderr
    removed = " ".join(line for line in done.stdout.splitlines() if line.startswith("removed"))
    assert f"{OLD}-api:{PREVIOUS}" in removed and f"{NEW}-api:4444444" in removed
    for kept in (f"{OLD}-api:{CURRENT}", f"{OLD}-web:latest", f"{NEW}-api:{TAG}", "postgres"):
        assert kept not in removed
    records = [line for line in done.stdout.splitlines() if line.startswith("prefix.")]
    assert sorted(records) == sorted([f"prefix.{TAG}", f"prefix.{CURRENT}"])
