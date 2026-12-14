#!/usr/bin/env python3
"""Validate agents/levels.yml against its schema (ITD-006, ITD-027).

Schema :
- version: int == 1
- updated: ISO date
- levels: exactly [L0, L1, L2, L3]
- agents: mapping name -> {tool: str, apps: {org: app-name}, branch_prefix: "<name>/"}
- repos: mapping "<Org>/<repo>" -> {agent: level}; every repo lists every agent,
  every level is one of `levels`, org is one of the allowed orgs, no duplicates.

Usage: python3 tools/check_levels.py [path]   (default: agents/levels.yml)
Exit code 0 when valid, 1 with one line per error otherwise.
"""
from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

import yaml

ORGS = {"The-Leapers", "xLab-London"}
LEVELS = ["L0", "L1", "L2", "L3"]
REPO_RE = re.compile(r"^(The-Leapers|xLab-London)/[A-Za-z0-9._-]+$")
AGENT_RE = re.compile(r"^[a-z][a-z0-9-]*$")


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys."""


def _construct_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key: {key}", key_node.start_mark
            )
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


def check(data) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["top level must be a mapping"]

    allowed = {"version", "updated", "levels", "agents", "repos"}
    for key in sorted(set(data) - allowed):
        errors.append(f"unknown top-level key: {key}")
    for key in sorted(allowed - set(data)):
        errors.append(f"missing top-level key: {key}")

    if data.get("version") != 1:
        errors.append("version must be 1")
    if not isinstance(data.get("updated"), dt.date):
        errors.append("updated must be an ISO date (YYYY-MM-DD)")
    if data.get("levels") != LEVELS:
        errors.append(f"levels must be exactly {LEVELS}")

    agents = data.get("agents")
    if not isinstance(agents, dict) or not agents:
        errors.append("agents must be a non-empty mapping")
        agents = {}
    for name, spec in agents.items():
        where = f"agents.{name}"
        if not isinstance(name, str) or not AGENT_RE.match(name):
            errors.append(f"{where}: name must match {AGENT_RE.pattern}")
        if not isinstance(spec, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        for key in sorted(set(spec) - {"tool", "apps", "branch_prefix"}):
            errors.append(f"{where}: unknown key {key}")
        if not isinstance(spec.get("tool"), str) or not spec.get("tool"):
            errors.append(f"{where}.tool: required string")
        if spec.get("branch_prefix") != f"{name}/":
            errors.append(f"{where}.branch_prefix: must be '{name}/'")
        apps = spec.get("apps")
        if not isinstance(apps, dict) or set(apps) != ORGS:
            errors.append(f"{where}.apps: must name one App for each org {sorted(ORGS)}")
        else:
            for org, app in apps.items():
                if not isinstance(app, str) or not app:
                    errors.append(f"{where}.apps.{org}: required string")

    repos = data.get("repos")
    if not isinstance(repos, dict) or not repos:
        errors.append("repos must be a non-empty mapping")
        repos = {}
    for repo, entry in repos.items():
        where = f"repos.{repo}"
        if not isinstance(repo, str) or not REPO_RE.match(repo):
            errors.append(f"{where}: must be '<org>/<repo>' with org in {sorted(ORGS)}")
        if not isinstance(entry, dict):
            errors.append(f"{where}: must be a mapping agent -> level")
            continue
        for agent in sorted(set(agents) - set(entry)):
            errors.append(f"{where}: missing agent {agent}")
        for agent in sorted(set(entry) - set(agents)):
            errors.append(f"{where}: unknown agent {agent}")
        for agent, level in entry.items():
            if level not in LEVELS:
                errors.append(f"{where}.{agent}: level must be one of {LEVELS}, got {level!r}")
    return errors


def main(argv: list[str]) -> int:
    path = Path(argv[1] if len(argv) > 1 else "agents/levels.yml")
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)
    except (OSError, yaml.YAMLError) as exc:
        print(f"{path}: {exc}")
        return 1
    errors = check(data)
    for err in errors:
        print(f"{path}: {err}")
    if not errors:
        repos = data["repos"]
        print(f"{path}: OK ({len(data['agents'])} agents x {len(repos)} repos = "
              f"{len(data['agents']) * len(repos)} entries)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
