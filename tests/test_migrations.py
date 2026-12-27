"""Run tools/migrations.py on temporary repositories. Database tests need Docker and always run in CI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import migrations  # noqa: E402

GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GITHUB_ACTIONS": ""}
NEEDS_DOCKER = unittest.skipUnless(os.environ.get("CI") or shutil.which("docker"), "Docker is not installed")


class Repo(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.repo = self.home / "repo"
        self.repo.mkdir()
        self.git("init", "--quiet", "--initial-branch=main")

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=self.repo,
                              env=GIT_ENV, check=True, capture_output=True, text=True).stdout

    def write(self, files):
        for name, content in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

    def commit(self, files=None):
        self.write(files or {})
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "--message", "change")

    def branch(self, files, name="feature"):
        self.git("switch", "--quiet", "--create", name, "main")
        self.commit(files)

    def tool(self, *args, path=None):
        env = {**GIT_ENV, "PATH": f"{path}:{os.environ['PATH']}"} if path else GIT_ENV
        result = subprocess.run([sys.executable, str(ROOT / "tools/migrations.py"), *args], cwd=self.repo,
                                capture_output=True, text=True, env=env)
        self.assertNotIn("Traceback", result.stderr)
        return result.returncode, result.stdout + result.stderr

    def assertFails(self, text, *args):
        code, output = self.tool(*(args or ("check", "--base", "main")))
        self.assertEqual(code, 1, output)
        self.assertIn(text, output)

    def assertPasses(self, *args):
        code, output = self.tool(*(args or ("check", "--base", "main")))
        self.assertEqual(code, 0, output)
        return output


class HistoryTest(Repo):
    def setUp(self):
        super().setUp()
        self.commit({"supabase/migrations/001_a.sql": "create table a (id int);",
                     "supabase/migrations/002_b.sql": "create table b (id int);",
                     "supabase/migrations/README.md": "notes"})

    def test_new_migration_at_the_end_passes(self):
        self.branch({"supabase/migrations/003_c.sql": "select 1;"})
        self.assertIn("1 new, 0 errors", self.assertPasses())

    def test_changed_migration_fails(self):
        self.branch({"supabase/migrations/001_a.sql": "create table a (id bigint);"})
        self.assertFails("001_a.sql is on main and must not change")

    def test_deleted_and_renamed_migration_fails(self):
        self.branch({})
        self.git("mv", "supabase/migrations/002_b.sql", "supabase/migrations/003_b.sql")
        self.commit()
        self.assertFails("002_b.sql is on main but this branch deletes or renames it")

    def test_repeated_number_fails(self):
        self.branch({"supabase/migrations/002_c.sql": "select 1;"})
        self.assertFails("version 2 is used more than once")

    def test_older_number_fails(self):
        self.branch({"supabase/migrations/000_c.sql": "select 1;"})
        self.assertFails("000_c.sql is older than supabase/migrations/002_b.sql")

    def test_number_taken_on_the_target_after_branching_fails(self):
        self.branch({"supabase/migrations/003_c.sql": "select 1;"})
        self.git("switch", "--quiet", "main")
        self.commit({"supabase/migrations/003_d.sql": "select 1;"})
        self.git("merge", "--quiet", "--no-edit", "feature")
        self.assertFails("version 3 is used more than once", "check", "--base", "HEAD^1")

    def test_merged_repeat_does_not_block_other_pull_requests(self):
        self.commit({"supabase/migrations/002_old.sql": "select 1;"})
        self.branch({"supabase/migrations/003_c.sql": "select 1;"})
        self.assertPasses()

    def test_unnumbered_name_fails(self):
        self.branch({"supabase/migrations/later.sql": "select 1;"})
        self.assertFails("a migration name must be")

    def test_first_migration_directory_passes(self):
        self.git("switch", "--quiet", "--orphan", "empty")
        self.commit({"README.md": "x"})
        self.git("switch", "--quiet", "--create", "first")
        self.commit({"migrations/0001_a.sql": "select 1;"})
        self.assertIn("1 new", self.assertPasses("check", "--base", "empty"))

    def test_plan_sees_only_migration_changes(self):
        self.branch({"src/a.ts": "one"})
        self.assertIn("directory=supabase/migrations\nkind=supabase\nchanged=false", self.assertPasses("plan", "--base", "main"))
        self.git("rm", "--quiet", "supabase/migrations/002_b.sql")
        self.commit()
        self.assertIn("changed=true", self.assertPasses("plan", "--base", "main"))

    def test_unknown_layout_fails(self):
        self.commit({"drizzle/0000_a.sql": "select 1;"})
        self.assertFails("expected one migration directory")


class DrizzleTest(Repo):
    def journal(self, *entries):
        return json.dumps({"entries": [{"idx": i, "when": when, "tag": tag} for i, (tag, when) in enumerate(entries)]})

    def setUp(self):
        super().setUp()
        self.commit({"drizzle/0000_a.sql": "create table a (id int);", "schema": "a",
                     "drizzle/meta/_journal.json": self.journal(("0000_a", 100))})

    def test_valid(self):
        self.branch({"drizzle/0001_b.sql": "select 1;", "drizzle/meta/_journal.json": self.journal(("0000_a", 100), ("0001_b", 200))})
        self.assertPasses()

    def test_migration_that_drizzle_would_skip_fails(self):
        self.branch({"drizzle/0001_b.sql": "select 1;", "drizzle/meta/_journal.json": self.journal(("0000_a", 100), ("0001_b", 90))})
        self.assertFails("Drizzle would skip it")

    def test_file_missing_from_journal_fails(self):
        self.branch({"drizzle/0001_b.sql": "select 1;"})
        self.assertFails("0001_b.sql is missing from meta/_journal.json")

    def test_schema_drift(self):
        generator = 'cmp -s schema applied || cp schema drizzle/0001_new.sql'
        self.write({"applied": "a"})
        self.assertPasses("check", "--base", "main", "--drift", generator)
        self.write({"schema": "a b"})
        self.assertFails("the schema and the migrations differ", "check", "--base", "main", "--drift", generator)
        self.assertFalse((self.repo / "drizzle/0001_new.sql").exists())

    def test_broken_generator_is_not_a_pass(self):
        self.assertFails("schema drift is unknown", "check", "--base", "main", "--drift", "exit 3")


class AlembicTest(Repo):
    def revision(self, name, down):
        return f'revision: str = "{name}"\ndown_revision = {down!r}\n'

    def setUp(self):
        super().setUp()
        self.commit({"alembic/versions/a.py": self.revision("a", None), "alembic/versions/b.py": self.revision("b", "a")})

    def test_one_head_passes(self):
        self.branch({"alembic/versions/c.py": self.revision("c", "b")})
        self.assertPasses()

    def test_two_heads_fail(self):
        self.branch({"alembic/versions/c.py": self.revision("c", "a")})
        self.assertFails("2 Alembic heads")

    def test_merge_revision_joins_heads(self):
        self.branch({"alembic/versions/c.py": self.revision("c", "a"), "alembic/versions/d.py": self.revision("d", ("b", "c"))})
        self.assertPasses()


class OverlapTest(Repo):
    def test_objects(self):
        found = migrations.objects("""
            -- create table ignored (id int);
            CREATE TABLE IF NOT EXISTS public.Teams (id int);
            drop policy if exists "read teams" on "public"."players";
            create or replace function private.can_read(x int) returns bool;
            create or replace view v_cards as select 1;
            create unique index i on only sessions (id);
            create trigger t before insert or update on public.logs for each row execute function f();
        """)
        self.assertEqual(found, {("table", "teams"), ("table", "players"), ("function", "private.can_read"),
                                 ("view", "v_cards"), ("table", "sessions"), ("table", "logs")})

    def test_two_pull_requests_on_one_policy_table_warn(self):
        self.commit({"supabase/migrations/001_a.sql": "create table cards (id int);"})
        self.branch({"supabase/migrations/002_b.sql": "create policy p on cards for select using (true);"})
        stub = self.home / "bin"
        stub.mkdir()
        (stub / "gh").write_text("""#!/bin/sh
case "$*" in
  *"pr list"*) echo '[{"number":7,"title":"mine"},{"number":8,"title":"same"},{"number":9,"title":"other"}]' ;;
  *pulls/8/files*|*pulls/9/files*) echo '[[{"filename":"supabase/migrations/003_x.sql","status":"added"}]]' ;;
  *refs/pull/8/head*) echo 'drop policy p on public.cards;' ;;
  *refs/pull/9/head*) echo 'create table unrelated (id int);' ;;
  *) exit 9 ;;
esac
""")
        (stub / "gh").chmod(0o755)
        code, output = self.tool("check", "--base", "main", "--repository", "o/r", "--pull-request", "7", path=stub)
        self.assertEqual(code, 0, output)
        self.assertIn("WARNING: o/r#8 also changes table cards", output)
        self.assertNotIn("#9", output)


@NEEDS_DOCKER
class RehearseTest(Repo):
    def setUp(self):
        super().setUp()
        self.commit({"migrations/0001_a.sql": "create table a (id int); insert into a values (1);"})

    def test_clean_install_and_upgrade(self):
        self.branch({"migrations/0002_b.sql": "alter table a add column name text;"})
        output = self.assertPasses("rehearse", "--base", "main")
        self.assertIn("ok   clean install: 2 migrations", output)
        self.assertIn("ok   upgrade from main: 1 new", output)

    def test_failing_migration(self):
        self.branch({"migrations/0002_b.sql": "alter table missing add column name text;"})
        self.assertFails("0002_b.sql failed", "rehearse", "--base", "main")

    def test_combine_runs_in_order_and_deletes_its_branch(self):
        self.branch({"migrations/0002_b.sql": "alter table a add column name text;"}, "b")
        self.branch({"migrations/0003_c.sql": "create index on a (name);"}, "c")
        self.branch({"migrations/0002_d.sql": "select 1;"}, "d")
        self.git("switch", "--quiet", "main")
        for number, name in ((1, "b"), (2, "c"), (3, "d")):
            self.git("update-ref", f"refs/pull/{number}/head", name)
        self.git("remote", "add", "origin", str(self.repo))
        before = self.git("branch", "--list")
        output = self.assertPasses("combine", "1", "2", "--base", "main", "--test", "test -f migrations/0003_c.sql")
        self.assertIn("ok   #1 merged, 1 new migrations\nok   #2 merged", output)
        self.assertRegex(output, r"temporary branch combine-\w+ deleted")
        self.assertFails("0002_b.sql is older than", "combine", "2", "1", "--base", "main")
        self.assertFails("version 2 is used more than once", "combine", "1", "3", "--base", "main")
        self.assertEqual(self.git("branch", "--list"), before)
        self.assertEqual(self.git("worktree", "list").count("\n"), 1)


if __name__ == "__main__":
    unittest.main()
