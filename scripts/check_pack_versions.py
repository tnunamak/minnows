#!/usr/bin/env python3
"""Reject changes to data-pack contents without a new version."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          stdout=subprocess.PIPE, text=True).stdout


def main() -> int:
    root = Path(git("rev-parse", "--show-toplevel").strip())
    tags = set(git("tag", "--list", "data-*-v*", cwd=root).splitlines())
    tags = {tag for tag in tags if re.fullmatch(r"data-.+-v\d+\.\d+\.\d+", tag)}
    if not tags:
        print("No published data tag found: fetch the repository's data tags and run the check again.")
        return 1
    failed = False
    # data/schemas contains shared validation schemas, not a released pack.
    for pack in sorted(path for path in (root / "data").iterdir() if path.is_dir() and path.name != "schemas"):
        folder = pack.relative_to(root).as_posix()
        manifest = pack / "pack.json"
        pattern = rf"data-{re.escape(pack.name)}-v(\d+)\.(\d+)\.(\d+)"
        published = [(tuple(map(int, match.groups())), tag)
                     for tag in tags if (match := re.fullmatch(pattern, tag))]
        if not manifest.is_file():
            if published:
                print(f"{folder} is missing pack.json: restore the pack version.")
            else:
                print(f"{folder} is not a data pack yet: add a pack.json or move it somewhere else.")
            failed = True
            continue
        try:
            contents = json.loads(manifest.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            print(f"{folder}/pack.json is not valid UTF-8.")
            failed = True
            continue
        except json.JSONDecodeError as error:
            print(f"{folder}/pack.json is not valid JSON (line {error.lineno}, column {error.colno}).")
            failed = True
            continue
        if not isinstance(contents, dict):
            print(f"{folder}/pack.json must contain a JSON object.")
            failed = True
            continue
        if "tag" not in contents:
            print(f"{folder}/pack.json is missing the tag field.")
            failed = True
            continue
        tag = contents["tag"]
        match = re.fullmatch(pattern, tag) if isinstance(tag, str) else None
        if match is None:
            print(f"{folder}/pack.json has an invalid data-pack tag.")
            failed = True
            continue
        version = tuple(map(int, match.groups()))
        if published:
            latest, latest_tag = max(published)
            if version < latest:
                print(f"{folder}/pack.json names {tag}, lower than published {latest_tag}: "
                      "give it a higher version.")
                failed = True
        if tag not in tags:
            continue
        # Compare the checked-out files (including local tracked/staged edits)
        # to the exact tag. Git diff omits untracked files; include them too, even ignored files
        # because the release tarball contains every file in the pack folder.
        tracked = git("diff", "--name-only", "--no-renames", "-z", f"refs/tags/{tag}", "--", folder, cwd=root)
        untracked = git("ls-files", "--others", "-z", "--", folder, cwd=root)
        files = sorted(set(tracked.split("\0") + untracked.split("\0")) - {""})
        if files:
            failed = True
            print(f"{folder} changed, but its version is still {tag}, which is already published: "
                  f"give it a new version in {folder}/pack.json and a changelog line.")
            for file in files:
                print(f"  {file}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
