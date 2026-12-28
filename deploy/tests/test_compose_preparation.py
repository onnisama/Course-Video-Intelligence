"""Exercise CD preparation and early refusal without running Docker services."""

import fcntl
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


DEPLOY_DIR = Path(__file__).resolve().parents[1]
PRODUCTION_COMPOSE = b"services:\n  web:\n    image: fixture:approved\n"
PREVIEW_COMPOSE = b"services:\n  web:\n    image: fixture:preview\n"


class ComposePreparationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base = self.root / "deployment directory"
        self.base.mkdir()
        self.checkout = self.root / "approved checkout"
        self.checkout.mkdir()
        self.pointer = self.base / "source-path"
        self.original_source = self.base / "original"
        self.original_source.mkdir()
        self.pointer.write_text(f"{self.original_source}\n")
        (self.base / ".env").write_text("POSTGRES_PASSWORD=fixture\n")
        (self.base / "loopback.yaml").touch()
        (self.checkout / "deploy").mkdir()
        self.git("init", "--quiet")
        self.git("config", "user.name", "Deployment test")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.checkout / "deploy/compose.yaml").write_bytes(PREVIEW_COMPOSE)
        (self.checkout / "docker-compose.prod.yml").write_bytes(PRODUCTION_COMPOSE)
        self.git("add", ".")
        self.git("commit", "--quiet", "-m", "Approved test templates")
        self.revision = self.git("rev-parse", "HEAD").strip()
        self.docker_log = self.root / "docker.log"
        docker = self.root / "docker"
        docker.write_text(
            """#!/bin/bash
printf '%s\\n' "$@" >> "$DOCKER_LOG"
[[ ${1-} == compose ]] || exit 1
case "${*: -2}" in
    'config --quiet') [[ ! ${CONFIG_FAIL-} ]] ;;
    '--format json')
        printf '%s\\n' '{"services":{"web":{"ports":[{"host_ip":"127.0.0.1","published":"18081","target":80,"protocol":"tcp"}]},"backend":{},"db":{}}}'
        ;;
    '-q db') exit 0 ;;
    *) exit 1 ;;
esac
"""
        )
        docker.chmod(0o700)
        self.env = {**os.environ, "PATH": f"{self.root}:{os.environ['PATH']}", "DOCKER_LOG": str(self.docker_log)}

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.checkout, *args], text=True)

    def prepare(self, target="integration", revision=None, config_fail=False):
        env = {**self.env}
        if config_fail:
            env["CONFIG_FAIL"] = "1"
        return subprocess.run(
            ["bash", DEPLOY_DIR / "stage-compose.sh", target, self.base, self.checkout, revision or self.revision],
            env=env, capture_output=True, text=True, timeout=10,
        )

    def source_path(self):
        return Path(self.pointer.read_text().strip())

    def deploy(self, expected_hash):
        # Keep the production entry point hard-coded; only redirect its base in the fixture.
        entry_point = DEPLOY_DIR / "preview-deploy.sh"
        isolated_script = entry_point.read_text().replace("base=/opt/course-video-prod-trial", f'base="{self.base}"')
        digest = "sha256:" + "a" * 64
        request = f"{self.revision} {expected_hash} {digest} {digest} fixture\nfixture-token\n"
        return subprocess.run(
            ["bash", "-c", isolated_script, "preview-deploy.sh", "integration"],
            input=request, env=self.env, capture_output=True, text=True, timeout=10,
        )

    def test_prepares_exact_git_bytes_and_can_repeat(self):
        (self.checkout / "docker-compose.prod.yml").write_bytes(b"uncommitted working tree bytes")
        first = self.prepare()
        self.assertEqual(first.returncode, 0, first.stderr)
        release = self.source_path()
        self.assertEqual((release / "docker-compose.prod.yml").read_bytes(), PRODUCTION_COMPOSE)
        self.assertIn(hashlib.sha256(PRODUCTION_COMPOSE).hexdigest(), first.stdout)
        self.assertIn(str(self.base / "loopback.yaml"), self.docker_log.read_text().splitlines())
        second = self.prepare()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.source_path(), release)
        self.assertEqual(list((self.base / "releases").iterdir()), [release])

    def test_preview_uses_its_own_compose(self):
        prepared = self.prepare(target="preview")
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        self.assertEqual((self.source_path() / "deploy/compose.yaml").read_bytes(), PREVIEW_COMPOSE)
        arguments = self.docker_log.read_text().splitlines()
        self.assertIn("course-video-integration", arguments)
        self.assertNotIn(str(self.base / "loopback.yaml"), arguments)

    def test_config_error_preserves_previous_pointer(self):
        result = self.prepare(config_fail=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Compose validation failed", result.stderr)
        self.assertEqual(self.source_path(), self.original_source)
        self.assertEqual(list((self.base / "releases").iterdir()), [])

    def test_invalid_commit_preserves_previous_pointer(self):
        for revision in ("HEAD", "1" * 40, self.git("rev-parse", "HEAD:docker-compose.prod.yml").strip()):
            with self.subTest(revision=revision):
                result = self.prepare(revision=revision)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.source_path(), self.original_source)
        self.assertFalse(self.docker_log.exists())

    def test_conflicting_stage_preserves_existing_files_and_pointer(self):
        release = self.base / "releases" / f"compose-integration-{self.revision}"
        release.mkdir(parents=True)
        conflict = release / "docker-compose.prod.yml"
        conflict.write_bytes(b"different bytes")
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("existing staged release", result.stderr)
        self.assertEqual(self.source_path(), self.original_source)
        self.assertEqual(conflict.read_bytes(), b"different bytes")
        self.assertFalse(self.docker_log.exists())

    def test_active_deployment_lock_preserves_pointer(self):
        with (self.base / "integration-deploy.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already running", result.stderr)
        self.assertEqual(self.source_path(), self.original_source)
        self.assertFalse(self.docker_log.exists())

    def test_deployment_reports_missing_and_mismatched_compose_before_docker(self):
        expected = hashlib.sha256(PRODUCTION_COMPOSE).hexdigest()
        missing = self.deploy(expected)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("Missing staged docker-compose.prod.yml", missing.stderr)
        self.assertIn("deploy/stage-compose.sh", missing.stderr)
        (self.original_source / "docker-compose.prod.yml").write_bytes(PREVIEW_COMPOSE)
        mismatch = self.deploy(expected)
        self.assertNotEqual(mismatch.returncode, 0)
        self.assertIn(f"expected {expected}", mismatch.stderr)
        self.assertIn(f"found {hashlib.sha256(PREVIEW_COMPOSE).hexdigest()}", mismatch.stderr)
        self.assertFalse(self.docker_log.exists())

    def test_deployment_accepts_the_staged_digest_and_checks_the_database(self):
        prepared = self.prepare()
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        expected = hashlib.sha256(PRODUCTION_COMPOSE).hexdigest()
        deployment = self.deploy(expected)
        self.assertNotEqual(deployment.returncode, 0)
        self.assertIn("Target database is not running", deployment.stderr)
        self.assertIn(f"-f\n{self.source_path() / 'docker-compose.prod.yml'}\n", self.docker_log.read_text())
