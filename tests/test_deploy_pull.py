"""deploy/server/deploy.sh, pull_images: an interrupted image download is tried
again, so a flaky link to GHCR doesn't fail the release.

The release of ebb4cd2 failed three times on it: the server's downloads of the
api and web images were cut off ("connection reset by peer") and the deploy
stopped at its first `docker compose pull`.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from tests.test_deploy_ready import TAG, function

pytestmark = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="a server script: bash, as on the VPS and in CI",
)


def pull_images(tmp_path, *, failures: int) -> subprocess.CompletedProcess:
    """Run pull_images with a stand-in `compose pull` that fails `failures` times."""
    count = tmp_path / "pulls"
    count.write_text("0", encoding="utf-8")
    script = (
        "set -euo pipefail\n"
        "log() { echo \"$*\"; }\nfail() { echo \"ERROR: $*\"; exit 1; }\n"
        "sleep() { echo \"slept $1\"; }\n"
        f"compose() {{ n=$(( $(cat '{count}') + 1 )); echo $n > '{count}'; echo \"compose $*\"; (( n > {failures} )); }}\n"
        "PULL_ATTEMPTS=5\n"
        + function("pull_images")
        + f"pull_images {TAG}\necho pulled\n"
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=tmp_path)


def test_a_clean_pull_runs_once(tmp_path):
    done = pull_images(tmp_path, failures=0)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count(f"compose {TAG} pull") == 1
    assert "slept" not in done.stdout


def test_an_interrupted_pull_is_tried_again_with_longer_waits(tmp_path):
    done = pull_images(tmp_path, failures=2)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.count(f"compose {TAG} pull") == 3
    assert "slept 15" in done.stdout and "slept 30" in done.stdout
    assert done.stdout.rstrip().endswith("pulled")


def test_it_gives_up_after_the_last_try_without_going_on(tmp_path):
    done = pull_images(tmp_path, failures=99)
    assert done.returncode == 1
    assert done.stdout.count(f"compose {TAG} pull") == 5
    assert "after 5 tries" in done.stdout
    assert "pulled" not in done.stdout
    assert "slept 75" not in done.stdout  # no wait after the last try
