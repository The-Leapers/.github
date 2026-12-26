"""Run the inline scripts of image-release.yml and deploy-compose.yml with fake docker and ssh commands."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
DIGEST = "sha256:" + "a" * 64
IMAGE = "ghcr.io/the-leapers/app"


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.output, self.log = self.dir / "output", self.dir / "log"

    def fake(self, name, body):
        path = self.dir / name
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)

    def run_step(self, workflow, name, **env):
        job = next(iter(yaml.safe_load((WORKFLOWS / f"{workflow}.yml").read_text())["jobs"].values()))
        script = next(step["run"] for step in job["steps"] if step.get("name") == name)
        return subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], capture_output=True, text=True,
            env={**os.environ, "PATH": f"{self.dir}:{os.environ['PATH']}", "LOG": str(self.log), "IMAGE": IMAGE,
                 "TAG": f"{IMAGE}:sha-1", "GITHUB_OUTPUT": str(self.output), "GITHUB_SHA": "1",
                 "GITHUB_STEP_SUMMARY": str(self.dir / "summary"), "RUNNER_TEMP": str(self.dir),
                 "TMPDIR": str(self.dir), **env})

    def test_push_only_from_main(self):
        for push, ref, image, code in (("true", "refs/heads/main", IMAGE, 0), ("false", "refs/pull/1/merge", IMAGE, 0),
                                       ("true", "refs/heads/feature", IMAGE, 1), ("false", "", f"{IMAGE}:latest", 1),
                                       ("false", "", "docker.io/x/y", 1)):
            with self.subTest(push=push, ref=ref, image=image):
                self.assertEqual(self.run_step("image-release", "Check the inputs", PUSH=push, REF=ref, IMAGE=image).returncode, code)

    def test_digest_of_this_image_is_recorded(self):
        self.fake("docker", f'[[ "$1" == push ]] || printf "%s\\n" "ghcr.io/other/app@sha256:{"b" * 64}" "{IMAGE}@{DIGEST}"')
        result = self.run_step("image-release", "Push and record the digest")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.output.read_text(), f"digest={DIGEST}\n")

    def test_missing_digest_fails(self):
        self.fake("docker", "true")
        self.assertEqual(self.run_step("image-release", "Push and record the digest").returncode, 1)

    def deploy(self, ssh="cat > \"$LOG\"; printf '%s ' \"$@\" >> \"$LOG\"", **env):
        self.fake("ssh", ssh)
        return self.run_step("deploy-compose", "Deploy the digest", **{
            "DIGEST": DIGEST, "TARGET": "deploy@example.com", "REF": "refs/heads/main", "SSH_KEY": "placeholder-key",
            "KNOWN_HOSTS": "placeholder-host", "GHCR_TOKEN": "placeholder-token", **env})

    def test_deploy_sends_token_on_stdin_and_digest_as_command(self):
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        token, arguments = self.log.read_text().split("\n", 1)
        self.assertEqual(token, "placeholder-token")
        self.assertTrue(arguments.strip().endswith(f"deploy@example.com {DIGEST}"))
        self.assertNotIn("placeholder", arguments + result.stdout + result.stderr)
        self.assertEqual([p for p in self.dir.rglob("key")], [])

    def test_deploy_rejects_bad_input_before_ssh(self):
        for env in ({"DIGEST": "latest"}, {"REF": "refs/heads/feature"}, {"TARGET": "-oProxyCommand=x@h"},
                    {"TARGET": "deploy@"}, {"SSH_KEY": ""}, {"KNOWN_HOSTS": ""}):
            with self.subTest(env=env):
                self.assertEqual(self.deploy(**env).returncode, 1)
                self.assertFalse(self.log.exists())

    def test_failed_server_script_fails_the_job(self):
        self.assertEqual(self.deploy(ssh="cat > /dev/null; exit 3").returncode, 3)


if __name__ == "__main__":
    unittest.main()
