"""Exercise CD preparation and early refusal without running Docker services."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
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
        self.preview_base = self.root / "preview deployment"
        self.base = self.root / "integration deployment"
        for base in (self.preview_base, self.base):
            base.mkdir()
            original = base / "original"
            original.mkdir()
            (base / "source-path").write_text(f"{original}\n")
            (base / ".env").write_text("POSTGRES_PASSWORD=fixture\n")
        self.original_source = self.base / "original"
        (self.base / "loopback.yaml").touch()
        self.checkout = self.root / "approved checkout"
        self.checkout.mkdir()

        # Redirect the fixed target paths in a test-only copy. Production has no test override.
        self.scripts = self.root / "scripts"
        self.scripts.mkdir()
        shutil.copyfile(DEPLOY_DIR / "stage-compose.sh", self.scripts / "stage-compose.sh")
        deploy_script = (DEPLOY_DIR / "preview-deploy.sh").read_text()
        deploy_script = deploy_script.replace("base=/opt/course-video-integration", f'base="{self.preview_base}"')
        deploy_script = deploy_script.replace("base=/opt/course-video-prod-trial", f'base="{self.base}"')
        (self.scripts / "preview-deploy.sh").write_text(deploy_script)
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
    '--format json')
        [[ ! ${CONFIG_FAIL-} ]] || exit 1
        printf '%s\\n' "$COMPOSE_CONFIG"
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

    def port_binding(self, port):
        return {"host_ip": "127.0.0.1", "published": str(port), "target": 80, "protocol": "tcp"}

    def valid_config(self, target):
        port = 18080 if target == "preview" else 18081
        return {"services": {"web": {"ports": [self.port_binding(port)]}, "backend": {}, "db": {}}}

    def prepare(self, target="integration", revision=None, base=None, config=None, config_fail=False):
        if base is None:
            base = self.preview_base if target == "preview" else self.base
        env = {**self.env, "COMPOSE_CONFIG": json.dumps(config or self.valid_config(target))}
        if config_fail:
            env["CONFIG_FAIL"] = "1"
        return subprocess.run(
            ["bash", self.scripts / "stage-compose.sh", target, base, self.checkout, revision or self.revision],
            env=env, capture_output=True, text=True, timeout=10,
        )

    def source_path(self, base=None):
        return Path(((base or self.base) / "source-path").read_text().strip())

    def deploy(self, expected_hash, config=None):
        digest = "sha256:" + "a" * 64
        request = f"{self.revision} {expected_hash} {digest} {digest} fixture\nfixture-token\n"
        env = {**self.env, "COMPOSE_CONFIG": json.dumps(config or self.valid_config("integration"))}
        return subprocess.run(
            ["bash", self.scripts / "preview-deploy.sh", "integration"],
            input=request, env=env, capture_output=True, text=True, timeout=10,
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
        self.assertEqual((self.source_path(self.preview_base) / "deploy/compose.yaml").read_bytes(), PREVIEW_COMPOSE)
        arguments = self.docker_log.read_text().splitlines()
        self.assertIn("course-video-integration", arguments)
        self.assertNotIn(str(self.base / "loopback.yaml"), arguments)
        self.assertEqual(self.source_path(), self.original_source)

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

    def test_wrong_target_preserves_both_pointers_even_with_deployment_lock_held(self):
        alias = self.root / "alias to integration"
        alias.symlink_to(self.base, target_is_directory=True)
        for target, base in (("preview", self.base), ("integration", self.preview_base)):
            with self.subTest(target=target, base=base):
                result = self.prepare(target=target, base=base)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Deployment directory does not match", result.stderr)
        with (self.base / "integration-deploy.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.prepare(target="preview", base=alias)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Deployment directory does not match preview", result.stderr)
        self.assertEqual(self.source_path(), self.original_source)
        self.assertEqual(self.source_path(self.preview_base), self.preview_base / "original")
        self.assertFalse((self.base / "preview-deploy.lock").exists())
        self.assertFalse((self.preview_base / "integration-deploy.lock").exists())
        self.assertFalse(self.docker_log.exists())

    def test_prepare_and_deploy_apply_the_same_port_policy(self):
        expected = hashlib.sha256(PRODUCTION_COMPOSE).hexdigest()
        (self.original_source / "docker-compose.prod.yml").write_bytes(PRODUCTION_COMPOSE)
        allowed = self.port_binding(18081)
        invalid = (
            ("web", [self.port_binding(18082)]),
            ("web", [{**allowed, "host_ip": "0.0.0.0"}]),
            ("web", [{**allowed, "target": 81}]),
            ("web", [{**allowed, "protocol": "udp"}]),
            ("web", [allowed, self.port_binding(18082)]),
            ("backend", [allowed]),
            ("db", [allowed]),
        )
        for service, ports in invalid:
            with self.subTest(service=service, ports=ports):
                config = self.valid_config("integration")
                config["services"][service]["ports"] = ports
                prepared = self.prepare(config=config)
                deployed = self.deploy(expected, config=config)
                for result in (prepared, deployed):
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("Expected only 127.0.0.1:18081 to be published", result.stderr)
                self.assertEqual(self.source_path(), self.original_source)
                self.assertEqual(list((self.base / "releases").iterdir()), [])
        self.assertNotIn("ps", self.docker_log.read_text().splitlines())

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
