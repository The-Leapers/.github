"""Run the inline scripts of the shared workflows against temporary git repositories."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
def jobs(name):
    return yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text())["jobs"]


NODE, PYTHON = jobs("test-node"), jobs("test-python")
JOBS = {**NODE, "scope": jobs("scope")["scope"], "audit-python": PYTHON["audit"]}
LIST = "# comment\ntasks/**\nAGENTS.md\n"
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}


def script(job, name):
    return next(step["run"] for step in JOBS[job]["steps"] if step.get("name") == name)


class RepositoryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.repo = Path(directory.name) / "repo"
        self.repo.mkdir()
        self.output = Path(directory.name) / "output"
        self.git("init", "--quiet", "--initial-branch=main")
        self.write({".github/no-ci-paths.txt": LIST, "src/a.ts": "one\n", "package.json": "{}\n"})
        self.commit()

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                       cwd=self.repo, env={**os.environ, **GIT_ENV}, check=True, capture_output=True)

    def write(self, files):
        for name, content in files.items():
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "--message", "change")

    def pull_request(self, files, base_files=None):
        """Check out the merge commit GitHub builds for a pull request."""
        self.git("switch", "--quiet", "--create", "feature")
        self.write(files)
        self.commit()
        self.git("switch", "--quiet", "main")
        if base_files:
            self.write(base_files)
            self.commit()
        self.git("merge", "--quiet", "--no-ff", "--no-edit", "feature")

    def run_script(self, job, name, **env):
        return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script(job, name)],
                              cwd=self.repo, capture_output=True, text=True,
                              env={**os.environ, **GIT_ENV, "GITHUB_OUTPUT": str(self.output), **env})


class PlanTest(RepositoryTest):
    def plan(self, event="pull_request", draft="false", stage="production", database="postgres", build="true"):
        self.output.write_text("")
        result = self.run_script("scope", "Decide which jobs run", EVENT=event, DRAFT=draft,
                                 STAGE=stage, DATABASE=database, BUILD=build)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        values = dict(line.split("=") for line in self.output.read_text().split())
        self.assertEqual(set(values), {"static", "test", "integration", "build", "audit"})
        return {name for name, value in values.items() if value == "true"}

    def test_task_only_change_runs_nothing(self):
        self.pull_request({"tasks/T-1.md": "task\n", "AGENTS.md": "rules\n"})
        self.assertEqual(self.plan(), set())

    def test_base_branch_changes_do_not_count(self):
        self.pull_request({"tasks/T-1.md": "task\n"}, base_files={"src/b.ts": "new\n"})
        self.assertEqual(self.plan(), set())

    def test_production_gates(self):
        self.pull_request({"src/a.ts": "two\n"})
        self.assertEqual(self.plan(draft="true"), {"static", "test"})
        self.assertEqual(self.plan(), {"static", "test", "integration", "build"})
        self.assertEqual(self.plan(database="none", build="false"), {"static", "test"})

    def test_development_gates(self):
        self.pull_request({"src/a.ts": "two\n"})
        self.assertEqual(self.plan(stage="development", draft="true"), {"static"})
        self.assertEqual(self.plan(stage="development"), {"static", "test", "build"})

    def test_r2_path_is_tested_at_production_level(self):
        self.pull_request({"supabase/migrations/1.sql": "select 1;\n"})
        self.assertEqual(self.plan(stage="development", draft="true"), {"static", "test"})
        self.assertEqual(self.plan(stage="development"), {"static", "test", "integration", "build"})

    def test_dependency_change_runs_audit(self):
        for lock in ("pnpm-lock.yaml", "apps/api/uv.lock"):
            with self.subTest(lock=lock):
                self.doCleanups()
                self.setUp()
                self.pull_request({lock: "lock\n"})
                self.assertIn("audit", self.plan(draft="true"))

    def test_file_moved_into_a_listed_folder_is_code(self):
        self.git("switch", "--quiet", "--create", "feature")
        (self.repo / "tasks").mkdir()
        self.git("mv", "src/a.ts", "tasks/a.ts")
        self.commit()
        self.git("switch", "--quiet", "main")
        self.git("merge", "--quiet", "--no-ff", "--no-edit", "feature")
        self.assertIn("static", self.plan())

    def test_unclear_cases_run(self):
        self.pull_request({"tasks/T-1.md": "task\n"})
        self.assertEqual(self.plan(event="workflow_dispatch", draft=""),
                         {"static", "test", "integration", "build", "audit"})
        (self.repo / ".github/no-ci-paths.txt").unlink()
        self.assertIn("test", self.plan())

    def test_unknown_stage_fails(self):
        for env in ({"STAGE": "prod", "DATABASE": "none"}, {"STAGE": "production", "DATABASE": "supabase"}):
            result = self.run_script("scope", "Decide which jobs run", EVENT="push", DRAFT="", BUILD="true", **env)
            self.assertNotEqual(result.returncode, 0)


class ScopeCheckTest(RepositoryTest):
    def test_title(self):
        for title, code in (("fix(auth): reject expired tokens", 0), ("feat!: drop v1", 0),
                            ("Stop participants", 1), ("fix: ", 1), ("$(exit 0)", 1)):
            with self.subTest(title=title):
                self.assertEqual(self.run_script("scope", "Check the pull request title", TITLE=title).returncode, code)

    def test_deploy_paths_must_match_the_list(self):
        name = "Check that deploy workflows ignore the same paths"
        workflow = "on:\n  push:\n    branches: [main]\n    paths-ignore: {}\n"
        self.assertEqual(self.run_script("scope", name).returncode, 0)
        self.write({".github/workflows/deploy.yml": workflow.format('["tasks/**", "AGENTS.md"]'),
                    ".github/workflows/other.yml": "on: [push]\n"})
        self.assertEqual(self.run_script("scope", name).returncode, 0)
        self.write({".github/workflows/deploy.yml": workflow.format('["tasks/**"]')})
        self.assertEqual(self.run_script("scope", name).returncode, 1)


class AuditTest(RepositoryTest):
    def audit(self, manager, reports):
        lock = "pnpm-lock.yaml" if manager == "pnpm" else "package-lock.json"
        self.write({lock: "before\n"})
        self.commit()
        self.pull_request({lock: "after\n"})
        binary = self.repo.parent / "bin"
        binary.mkdir()
        for version, report in reports.items():
            (binary / version).write_text(json.dumps(report))
        fake = binary / manager
        fake.write_text(f'#!/bin/bash\ncat "{binary}/$(cat {lock})"\nexit 1\n')
        fake.chmod(0o755)
        return self.run_script("audit", "Reject high and critical advisories this pull request adds", PM=manager,
                               LOCK=lock, EVENT="pull_request", PATH=f"{binary}:{os.environ['PATH']}")

    @staticmethod
    def pnpm(*rows):
        return {"advisories": {str(i): {"id": i, "github_advisory_id": a, "severity": s, "module_name": "m"}
                               for i, (a, s) in enumerate(rows)}}

    @staticmethod
    def npm(*rows):
        return {"vulnerabilities": {a: {"via": ["parent", {"url": f"https://x/{a}", "severity": s, "name": "m"}]}
                                    for a, s in rows}}

    def test_existing_advisory_passes(self):
        old = self.pnpm(("GHSA-old", "critical"))
        self.assertEqual(self.audit("pnpm", {"before": old, "after": old}).returncode, 0)

    def test_added_advisory_fails(self):
        for manager, make in (("pnpm", self.pnpm), ("npm", self.npm)):
            with self.subTest(manager=manager):
                self.doCleanups()
                self.setUp()
                result = self.audit(manager, {"before": make(("GHSA-old", "high")),
                                              "after": make(("GHSA-old", "high"), ("GHSA-new", "critical"))})
                self.assertEqual(result.returncode, 1)
                self.assertIn("GHSA-new", result.stdout)
                self.assertNotIn("GHSA-old", result.stdout)

    def test_added_moderate_advisory_passes(self):
        self.assertEqual(self.audit("npm", {"before": self.npm(), "after": self.npm(("GHSA-new", "moderate"))}).returncode, 0)

    def test_failed_audit_is_not_a_pass(self):
        result = self.audit("pnpm", {"before": self.pnpm(), "after": {"error": {"code": "ENOTFOUND"}}})
        self.assertNotEqual(result.returncode, 0)


class PythonAuditTest(RepositoryTest):
    def audit(self, before, after):
        """Each uv.lock holds the report that a fake uv prints."""
        if before is not None:
            self.write({"uv.lock": json.dumps(before)})
            self.commit()
        self.pull_request({"uv.lock": json.dumps(after)})
        binary = self.repo.parent / "bin"
        binary.mkdir()
        (binary / "uv").write_text("#!/bin/bash\ncat uv.lock\nexit 1\n")
        (binary / "uv").chmod(0o755)
        return self.run_script("audit-python", "Reject advisories this pull request adds",
                               EVENT="pull_request", PATH=f"{binary}:{os.environ['PATH']}")

    @staticmethod
    def report(*ids):
        return {"vulnerabilities": [{"id": i, "dependency": {"name": "m", "version": "1"}, "fix_versions": ["2"]}
                                    for i in ids]}

    def test_existing_advisory_passes(self):
        self.assertEqual(self.audit(self.report("GHSA-old"), self.report("GHSA-old")).returncode, 0)

    def test_added_advisory_fails(self):
        result = self.audit(self.report("GHSA-old"), self.report("GHSA-old", "GHSA-new"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("GHSA-new", result.stdout)
        self.assertNotIn("GHSA-old", result.stdout)

    def test_first_lock_file_counts_as_added(self):
        self.assertEqual(self.audit(None, self.report("GHSA-new")).returncode, 1)

    def test_failed_audit_is_not_a_pass(self):
        self.assertNotEqual(self.audit(self.report(), {"error": "offline"}).returncode, 0)


class ResultTest(RepositoryTest):
    def result(self, scope="success", plan=None, **jobs):
        needs = {"scope": {"result": scope, "outputs": plan or {}}}
        needs.update({job: {"result": jobs.get(job, "success"), "outputs": {}} for job in ("static", "test", "build", "audit")})
        return self.run_script("ci", "Check every result", NEEDS=json.dumps(needs)).returncode

    def test_results(self):
        skip = {"static": "false", "test": "false", "build": "false", "audit": "false"}
        skipped = {job: "skipped" for job in skip}
        self.assertEqual(self.result(), 0)
        self.assertEqual(self.result(plan=skip, **skipped), 0)
        self.assertEqual(self.result(plan={**skip, "test": "true"}, **skipped), 1)
        self.assertEqual(self.result(scope="failure", plan=skip, **skipped), 1)
        self.assertEqual(self.result(test="failure"), 1)
        self.assertEqual(self.result(build="cancelled", plan=skip), 1)


class PinTest(unittest.TestCase):
    def test_external_actions_and_images_are_pinned(self):
        for path in WORKFLOWS.glob("*.yml"):
            text = path.read_text()
            for target in re.findall(r"uses: (\S+)", text):
                if not target.startswith("./"):
                    self.assertRegex(target, r"@[0-9a-f]{40}$", path.name)

    def test_ci_waits_for_every_job(self):
        for workflow in (NODE, PYTHON):
            self.assertEqual(set(workflow["ci"]["needs"]), set(workflow) - {"ci"})

    def test_audit_does_not_cache(self):
        """audit installs nothing, so saving a package cache fails the job when no cache exists yet."""
        node = next(s for s in NODE["audit"]["steps"] if "setup-node" in s.get("uses", ""))
        uv = next(s for s in PYTHON["audit"]["steps"] if "setup-uv" in s.get("uses", ""))
        self.assertNotIn("cache", node["with"])
        self.assertIs(node["with"]["package-manager-cache"], False)
        self.assertIs(uv["with"]["enable-cache"], False)

    def test_result_check_is_the_same_everywhere(self):
        self.assertEqual(NODE["ci"]["steps"], PYTHON["ci"]["steps"])


if __name__ == "__main__":
    unittest.main()
