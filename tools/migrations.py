#!/usr/bin/env python3
"""Check and rehearse database migrations (T-128, K-81, K-82). Needs git; rehearse and combine also need Docker.

  migrations.py check --base origin/main        history rules, schema drift, objects shared with other open PRs
  migrations.py rehearse --base origin/main     clean install and upgrade on a real, throwaway PostgreSQL
  migrations.py combine 12 15 --base main       merge PRs in this order on a temporary branch and rehearse them

It never connects to an existing database: every database here is a container this script starts and removes.
Layouts: supabase (NNN_x.sql or timestamp_x.sql), drizzle (meta/_journal.json), alembic, sql (plain numbered files).
"""
import argparse
import ast
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

DIRECTORIES = ("supabase/migrations", "drizzle", "packages/db/drizzle", "alembic/versions", "migrations")
NAME = r'((?:"[^"]+"|[a-z_][\w$]*)(?:\s*\.\s*(?:"[^"]+"|[a-z_][\w$]*))?)'
OBJECTS = [
    ("table", rf"\b(?:create|alter|drop)\s+(?:foreign\s+|unlogged\s+)?table\s+(?:if\s+(?:not\s+)?exists\s+)?(?:only\s+)?{NAME}"),
    ("view", rf"\b(?:create|alter|drop)\s+(?:or\s+replace\s+)?(?:materialized\s+)?view\s+(?:if\s+(?:not\s+)?exists\s+)?{NAME}"),
    ("function", rf"\b(?:create|alter|drop)\s+(?:or\s+replace\s+)?(?:function|procedure)\s+(?:if\s+exists\s+)?{NAME}"),
    # A policy or trigger belongs to its table: two PRs that rewrite one table's policies must be ordered.
    ("table", rf'\b(?:create|alter|drop)\s+policy\s+(?:if\s+exists\s+)?(?:"[^"]+"|\w+)\s+on\s+{NAME}'),
    ("table", rf'\bcreate\s+(?:or\s+replace\s+)?(?:constraint\s+)?trigger\s+(?:"[^"]+"|\w+)[^;]*?\bon\s+{NAME}'),
    ("table", rf"\bcreate\s+(?:unique\s+)?index\s+[^;]*?\bon\s+(?:only\s+)?{NAME}"),
]


class Failure(Exception):
    pass


def run(*command, cwd=None, env=None, check=True, quiet=True, stdin=None):
    result = subprocess.run([str(c) for c in command], cwd=cwd, env={**os.environ, **(env or {})}, text=True,
                            input=stdin, stdout=subprocess.PIPE if quiet else None,
                            stderr=subprocess.PIPE if quiet else None)
    if check and result.returncode:
        detail = ((result.stderr or "") + (result.stdout or "")).strip()[-3000:]
        raise Failure(f"{shlex.join(str(c) for c in command)[:200]} failed\n{detail}")
    return (result.stdout or "") if check else result


def annotate(level, message):
    """GitHub shows ::error:: and ::warning:: lines on the pull request; elsewhere print plain text."""
    if os.environ.get("GITHUB_ACTIONS"):
        message = message.replace("%", "%25").replace("\n", "%0A")
        print(f"::{level}::{message}")
    else:
        print(f"{level.upper()}: {message}")


class Layout:
    def __init__(self, root, directory=None, kind=None):
        self.root = Path(root).resolve()
        found = [d for d in DIRECTORIES if (self.root / d).is_dir()]
        if not directory and len(found) != 1:
            raise Failure(f"expected one migration directory, found {found or 'none'}; pass --dir")
        self.directory = (directory or found[0]).strip("/")
        if not (self.root / self.directory).is_dir():
            raise Failure(f"{self.directory} does not exist")
        path = self.root / self.directory
        self.kind = kind or (
            "drizzle" if (path / "meta/_journal.json").exists()
            else "supabase" if self.directory.endswith("supabase/migrations")
            else "alembic" if any(path.glob("*.py")) else "sql")

    def owns(self, name):
        """Direct children only: rollback scripts and snapshots live in subdirectories."""
        relative = name[len(self.directory) + 1:] if name.startswith(self.directory + "/") else ""
        suffix = ".py" if self.kind == "alembic" else ".sql"
        return bool(relative) and "/" not in relative and relative.endswith(suffix) and relative != "__init__.py"

    def git(self, *args):
        return run("git", *args, cwd=self.root)

    def at(self, ref):
        names = self.git("ls-tree", "-r", "--name-only", "-z", "--full-tree", ref, "--", self.directory).split("\0")
        return [n for n in names if self.owns(n)]

    def current(self):
        return sorted(f"{self.directory}/{p.name}" for p in (self.root / self.directory).iterdir()
                      if p.is_file() and self.owns(f"{self.directory}/{p.name}"))

    def journal(self, ref=None):
        name = f"{self.directory}/meta/_journal.json"
        if ref:
            if not self.git("ls-tree", "--name-only", "--full-tree", ref, "--", name).strip():
                return []
            return json.loads(self.git("show", f"{ref}:{name}"))["entries"]
        return json.loads((self.root / name).read_text())["entries"]

    def ordered(self, ref=None):
        if self.kind == "drizzle":
            return [f"{self.directory}/{e['tag']}.sql" for e in self.journal(ref)]
        return sorted(self.at(ref) if ref else self.current())


def version(name):
    match = re.match(r"(\d+)_.+", Path(name).name)
    return match.group(1) if match else None


def check_history(layout, base):
    """Errors: changed or deleted, invalid, repeated, or older than the target branch."""
    errors = []
    before, after = layout.at(base), layout.current()
    for name in before:
        path = layout.root / name
        if not path.exists():
            errors.append(f"{name} is on {base} but this branch deletes or renames it; add a new migration instead")
        elif path.read_text() != layout.git("show", f"{base}:{name}"):
            errors.append(f"{name} is on {base} and must not change; add a new migration instead")
    new = [n for n in after if n not in before]
    if layout.kind == "alembic":
        return errors, new

    versions = {}
    for name in after:
        number = version(name)
        if number is None:
            if name in new:
                errors.append(f"{name}: a migration name must be <number>_<description>.sql")
            continue
        versions.setdefault(int(number), []).append(name)
    for number, names in sorted(versions.items()):
        # A repeat that is already merged cannot be fixed by this pull request.
        if len(names) > 1 and any(n in new for n in names):
            errors.append(f"version {number} is used more than once: {', '.join(names)}")
    numbered = [n for n in before if version(n)]
    if numbered:
        last = max(numbered, key=lambda n: int(version(n)))
        for name in new:
            if version(name) and int(version(name)) < int(version(last)):
                errors.append(f"{name} is older than {last}, the last migration on {base}; regenerate it at the end")

    if layout.kind == "drizzle":
        old, entries = layout.journal(base), layout.journal()
        if entries[:len(old)] != old:
            errors.append(f"{layout.directory}/meta/_journal.json changes entries that are on {base}")
        tags = [e["tag"] for e in entries]
        files = [Path(n).stem for n in after]
        for tag in sorted(set(tags) ^ set(files)):
            where = "has no file" if tag in tags else "is missing from meta/_journal.json, so it never runs"
            errors.append(f"{layout.directory}/{tag}.sql {where}")
        # Drizzle skips an entry whose `when` is not later than the last applied one, without an error.
        for previous, entry in zip(entries, entries[1:]):
            if entry["when"] <= previous["when"] and entry not in old:
                errors.append(f"{entry['tag']}: its journal time is not later than {previous['tag']}, so Drizzle would skip it")
    return errors, new


def check_heads(layout):
    parents, revisions = set(), {}
    for name in layout.current():
        values = {}
        for node in ast.parse((layout.root / name).read_text()).body:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
            for target in targets:
                if isinstance(target, ast.Name) and target.id in ("revision", "down_revision") and node.value:
                    values[target.id] = ast.literal_eval(node.value)
        if "revision" not in values:
            continue
        if values["revision"] in revisions:
            return [f"revision {values['revision']} is used by {revisions[values['revision']]} and {name}"]
        revisions[values["revision"]] = name
        down = values.get("down_revision")
        parents.update([down] if isinstance(down, str) else down or [])
    heads = sorted(name for revision, name in revisions.items() if revision not in parents)
    return [f"{len(heads)} Alembic heads: {', '.join(heads)}; regenerate the later one on top of the other"] if len(heads) > 1 else []


def check_drift(layout, command):
    """The generator must have nothing left to write. It runs on a copy, so the checkout stays clean."""
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory) / "repo"
        shutil.copytree(layout.root, copy, symlinks=True, ignore=shutil.ignore_patterns(".git", ".next", "dist"))
        folder = copy / layout.directory
        before = {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        # No terminal: a rename question from the generator fails instead of waiting for an answer.
        result = subprocess.run(["bash", "-c", command], cwd=copy, text=True, stdin=subprocess.DEVNULL, timeout=600,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env={**os.environ, "CI": "1"})
        after = {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
        changed = sorted(str(n) for n in set(before) | set(after) if before.get(n) != after.get(n))
        if changed:
            return [f"the schema and the migrations differ; `{command}` still writes: {', '.join(changed)}"]
        if result.returncode or re.search(r"\berror\b|interactive prompts", result.stdout, re.I):
            return [f"`{command}` failed, so schema drift is unknown\n{result.stdout[-1500:]}"]
        return []


def objects(sql):
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"--[^\n]*", " ", sql)
    found = set()
    for kind, pattern in OBJECTS:
        for match in re.finditer(pattern, sql, re.I):
            parts = [p.strip() for p in re.findall(r'"[^"]+"|[\w$]+', match.group(1))]
            name = ".".join(p[1:-1] if p.startswith('"') else p.lower() for p in parts)
            found.add((kind, name[len("public."):] if name.startswith("public.") else name))
    return found


def alembic_sql(text):
    """Good enough for a warning: op.<verb>_<object>("name") calls and raw SQL strings."""
    found = objects(text)
    for verb, name in re.findall(r"\bop\.(\w+)\(\s*[\"'](\w+)[\"']", text):
        if verb.endswith("_table") or "column" in verb:
            found.add(("table", name))
    return found


def touched(layout, texts):
    reader = alembic_sql if layout.kind == "alembic" else objects
    return set().union(*(reader(t) for t in texts)) if texts else set()


def check_overlap(layout, target, new, pull_request, repository):
    mine = touched(layout, [(layout.root / n).read_text() for n in new])
    if not mine:
        return []
    pulls = json.loads(run("gh", "pr", "list", "--repo", repository, "--state", "open", "--base", target,
                           "--limit", "200", "--json", "number", cwd=layout.root))
    warnings = []
    for pull in pulls:
        number = pull["number"]
        if number == pull_request:
            continue
        files = json.loads(run("gh", "api", "--paginate", "--slurp", f"repos/{repository}/pulls/{number}/files?per_page=100"))
        texts = []
        for item in (i for page in files for i in page):
            if item["status"] == "added" and layout.owns(item["filename"]):
                texts.append(run("gh", "api", "-H", "Accept: application/vnd.github.raw+json",
                                 f"repos/{repository}/contents/{item['filename']}?ref=refs/pull/{number}/head"))
        shared = sorted(mine & touched(layout, texts))
        if shared:
            names = ", ".join(f"{kind} {name}" for kind, name in shared)
            warnings.append(f"{repository}#{number} also changes {names}. The one applied last silently wins: "
                            "combine the two, or merge them in a written order.")
    return warnings


# --- rehearsal -----------------------------------------------------------------------------------

def free_ports(count):
    sockets = [socket.socket() for _ in range(count)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


class Postgres:
    """A throwaway container; its data is gone when the block ends."""
    def __init__(self, version):
        self.image, self.name = f"postgres:{version}-alpine", f"migrations-{uuid.uuid4().hex[:10]}"

    def __enter__(self):
        run("docker", "run", "--detach", "--rm", "--name", self.name, "--tmpfs", "/var/lib/postgresql",
            "-e", "POSTGRES_PASSWORD=postgres", "-p", "127.0.0.1::5432", self.image)
        try:
            for _ in range(120):
                # TCP, not the socket: the image starts a socket-only server first and restarts it.
                if run("docker", "exec", self.name, "pg_isready", "-h", "127.0.0.1", "-U", "postgres", check=False).returncode == 0:
                    break
                time.sleep(0.5)
            else:
                raise Failure("PostgreSQL did not start in 60 seconds")
            self.port = run("docker", "port", self.name, "5432/tcp").split(":")[-1].strip()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        run("docker", "rm", "--force", "--volumes", self.name, check=False)

    def database(self, name):
        run("docker", "exec", self.name, "createdb", "-U", "postgres", name)
        return f"postgresql://postgres:postgres@127.0.0.1:{self.port}/{name}"

    def apply(self, database, label, sql):
        result = run("docker", "exec", "-i", self.name, "psql", "-U", "postgres", "-d", database, "-X", "-q",
                     "-v", "ON_ERROR_STOP=1", "--single-transaction", "-f", "-", stdin=sql, check=False)
        if result.returncode:
            raise Failure(f"{label} failed\n{result.stderr.strip()[-2000:]}")


def rehearse_files(layout, base, version_number):
    before, after = layout.ordered(base), layout.ordered()
    with Postgres(version_number) as server:
        server.database("clean")
        for name in after:
            server.apply("clean", f"clean install: {name}", (layout.root / name).read_text())
        print(f"ok   clean install: {len(after)} migrations")
        server.database("upgrade")
        for name in before:
            server.apply("upgrade", f"{base}: {name}", layout.git("show", f"{base}:{name}"))
        new = [n for n in after if n not in before]
        for name in new:
            server.apply("upgrade", f"upgrade: {name}", (layout.root / name).read_text())
        print(f"ok   upgrade from {base}: {len(new)} new")


def rehearse_alembic(layout, base, version_number, command):
    before = layout.at(base)
    with Postgres(version_number) as server, tempfile.TemporaryDirectory() as directory:
        def alembic(root, url):
            run("bash", "-c", command, cwd=root, env={"DATABASE_URL": url})
        alembic(layout.root, server.database("clean"))
        print(f"ok   clean install: {len(layout.current())} migrations")
        old = Path(directory) / "base"
        run("git", "worktree", "add", "--quiet", "--detach", old, base, cwd=layout.root)
        try:
            url = server.database("upgrade")
            if before:
                alembic(old, url)
            alembic(layout.root, url)
        finally:
            run("git", "worktree", "remove", "--force", old, cwd=layout.root, check=False)
        print(f"ok   upgrade from {base}")


def rehearse_supabase(layout, base):
    """Supabase's own image and CLI: migrations use its auth, storage and realtime schemas."""
    before, after = layout.at(base), layout.current()
    source = (layout.root / layout.directory).parent
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory) / "supabase"
        shutil.copytree(source, work, ignore=shutil.ignore_patterns(".temp", ".branches", ".env*", "functions"))
        config = work / "config.toml"
        text = config.read_text() if config.exists() else ""
        project = f"migrations-{uuid.uuid4().hex[:10]}"
        # A separate project and free ports: a developer's running stack is never touched.
        text = re.sub(r"(?m)^\s*project_id\s*=.*\n", "", text)
        keys = re.findall(r"(?m)^\s*#?\s*\w*port\s*=\s*\d+", text)
        ports = iter(free_ports(len(keys) + 2))
        text = re.sub(r"(?m)^(\s*\w*port\s*=\s*)\d+", lambda m: m.group(1) + str(next(ports)), text)
        if not re.search(r"(?m)^\[db\]", text):
            text += f"\n[db]\nport = {next(ports)}\nshadow_port = {next(ports)}\n"
        # Seeds are data, not schema; only the migrations are rehearsed.
        text = re.sub(r"(?ms)^\[db\.seed\].*?(?=^\[|\Z)", "", text) + "\n[db.seed]\nenabled = false\n"
        config.write_text(f'project_id = "{project}"\n' + text)
        folder = work / "migrations"

        def fill(names, ref=None):
            shutil.rmtree(folder)
            folder.mkdir()
            for name in names:
                content = layout.git("show", f"{ref}:{name}") if ref else (layout.root / name).read_text()
                (folder / Path(name).name).write_text(content)

        def cli(*args):
            run("supabase", *args, "--workdir", directory, cwd=directory)
        try:
            fill(before, base)
            cli("db", "start")
            fill(after)
            cli("migration", "up", "--local")
            print(f"ok   upgrade from {base}: {len([n for n in after if n not in before])} new")
            # Removed and started again rather than `db reset`, which also needs the API containers.
            cli("stop", "--no-backup")
            cli("db", "start")
            print(f"ok   clean install: {len(after)} migrations")
        finally:
            run("supabase", "stop", "--no-backup", "--workdir", directory, cwd=directory, check=False)


def rehearse(layout, base, args):
    if layout.kind == "supabase":
        rehearse_supabase(layout, base)
    elif layout.kind == "alembic":
        rehearse_alembic(layout, base, args.postgres, args.alembic)
    else:
        rehearse_files(layout, base, args.postgres)


# --- commands ------------------------------------------------------------------------------------

def command_plan(args):
    """GITHUB_OUTPUT lines. Any change in the directory counts, also a deleted file."""
    layout = Layout(args.root, args.dir, args.kind)
    changed = run("git", "diff", "--name-only", args.base, "--", layout.directory, cwd=layout.root).strip()
    print(f"directory={layout.directory}\nkind={layout.kind}\nchanged={'true' if changed else 'false'}")


def command_check(args):
    layout = Layout(args.root, args.dir, args.kind)
    errors, new = check_history(layout, args.base)
    if layout.kind == "alembic":
        errors += check_heads(layout)
    if args.drift:
        errors += check_drift(layout, args.drift)
    for error in errors:
        annotate("error", error)
    if args.repository:
        for warning in check_overlap(layout, args.target or args.base.replace("origin/", "", 1), new, args.pull_request, args.repository):
            annotate("warning", warning)
    print(f"{layout.kind} {layout.directory}: {len(layout.current())} migrations, {len(new)} new, {len(errors)} errors")
    return bool(errors)


def command_rehearse(args):
    rehearse(Layout(args.root, args.dir, args.kind), args.base, args)


def command_combine(args):
    root = Path(args.root).resolve()
    branch = f"combine-{uuid.uuid4().hex[:8]}"
    base = f"{args.remote}/{args.base}"
    identity = ["-c", "user.name=db-combine", "-c", "user.email=db-combine@localhost", "-c", "commit.gpgsign=false"]
    run("git", "fetch", "--quiet", args.remote, args.base, cwd=root)
    with tempfile.TemporaryDirectory() as directory:
        tree = Path(directory) / "tree"
        run("git", "worktree", "add", "--quiet", "-b", branch, tree, base, cwd=root)
        print(f"temporary branch {branch} from {base}")
        try:
            failed = False
            for number in args.pulls:
                run("git", "fetch", "--quiet", args.remote, f"pull/{number}/head", cwd=tree)
                previous = run("git", "rev-parse", "HEAD", cwd=tree).strip()
                merged = run("git", *identity, "merge", "--quiet", "--no-ff", "-m", f"combine #{number}", "FETCH_HEAD", cwd=tree, check=False)
                if merged.returncode:
                    conflicts = run("git", "diff", "--name-only", "--diff-filter=U", cwd=tree).split()
                    raise Failure(f"#{number} does not merge after the previous ones: {', '.join(conflicts) or merged.stderr}")
                # Checked against the branch as it is after the previous pull request, as at a real merge.
                errors, new = check_history(Layout(tree, args.dir, args.kind), previous)
                for error in errors:
                    annotate("error", f"#{number}: {error}")
                failed |= bool(errors)
                print(f"{'FAIL' if errors else 'ok  '} #{number} merged, {len(new)} new migrations")
            layout = Layout(tree, args.dir, args.kind)
            if layout.kind == "alembic":
                for error in check_heads(layout):
                    annotate("error", error)
                    failed = True
            if failed:
                return True
            rehearse(layout, base, args)
            if args.test:
                run("bash", "-c", args.test, cwd=tree, quiet=False)
                print(f"ok   {args.test}")
        finally:
            run("git", "worktree", "remove", "--force", tree, cwd=root, check=False)
            run("git", "branch", "--quiet", "-D", branch, cwd=root, check=False)
            left = run("git", "branch", "--list", branch, cwd=root).strip()
            print(f"temporary branch {branch} {'could not be deleted' if left else 'deleted'}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, function in (("plan", command_plan), ("check", command_check), ("rehearse", command_rehearse), ("combine", command_combine)):
        sub = commands.add_parser(name)
        sub.set_defaults(function=function)
        sub.add_argument("--root", default=".")
        sub.add_argument("--dir", help="migration directory; found by itself when there is only one")
        sub.add_argument("--kind", choices=("supabase", "drizzle", "alembic", "sql"))
        sub.add_argument("--base", required=True, help="target branch")
        if name in ("rehearse", "combine"):
            sub.add_argument("--postgres", default="17", help="PostgreSQL major version (not for supabase)")
            sub.add_argument("--alembic", default="uv run alembic upgrade head", help="upgrade command; reads DATABASE_URL")
        if name == "check":
            sub.add_argument("--drift", help='generator command, e.g. "pnpm exec drizzle-kit generate"')
            sub.add_argument("--repository", help="owner/name; warns about other open PRs (needs gh)")
            sub.add_argument("--target", help="compare with open PRs into this branch (default: from --base)")
            sub.add_argument("--pull-request", type=int, help="this PR's number, left out of the comparison")
        if name == "combine":
            sub.add_argument("pulls", nargs="+", type=int)
            sub.add_argument("--remote", default="origin")
            sub.add_argument("--test", help='runs in the combined tree, e.g. "pnpm install && pnpm test"')
    args = parser.parse_args(argv)
    try:
        return int(bool(args.function(args)))
    except Failure as failure:
        annotate("error", str(failure))
        return 1


if __name__ == "__main__":
    sys.exit(main())
