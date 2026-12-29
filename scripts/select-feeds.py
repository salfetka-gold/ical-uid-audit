#!/usr/bin/env python3
"""Resolve the Action's files input; the audit CLI still receives literal paths."""
import os
from pathlib import Path
import re
import subprocess
import sys


class SelectionError(Exception):
    pass


def git(*args, optional=False):
    result = subprocess.run(
        ["git", "--literal-pathspecs", *args],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
    )
    if result.returncode and not optional:
        raise SelectionError("could not read Git paths for files")
    return result.stdout if not result.returncode else None


def records(data):
    return (os.fsdecode(record) for record in data.split(b"\0") if record)


def tree(commit, prefix):
    entries = {}
    if commit:
        for record in records(git("ls-tree", "-rz", "--full-tree", commit)):
            meta, path = record.split("\t", 1)
            if path.startswith(prefix):
                entries[path[len(prefix):]] = meta.split(" ", 1)[0]
    return entries


def relative(path):
    return not path.is_absolute() and not {"..", ".git"}.intersection(path.parts)


def pattern(path):
    regex = ""
    for i, part in enumerate(path.parts):
        if part == "**":
            regex += "(?:[^/]+/)*"
        else:
            regex += "".join(
                "[^/]*" if char == "*" else "[^/]" if char == "?" else re.escape(char)
                for char in re.sub(r"\*+", "*", part)
            )
            if i < len(path.parts) - 1:
                regex += "/"
    return re.compile(regex).fullmatch


def in_checkout(path):
    # Inspect from the root down so even stat does not follow a symlinked directory.
    return relative(path) and all(
        not parent.is_symlink() and not os.path.lexists(parent / ".git")
        for parent in reversed(path.parents) if parent != Path(".")
    )


def is_candidate(name):
    path = Path(name)
    return in_checkout(path) and not path.is_symlink() and path.is_file()


def select(lines, ref):
    paths = [Path(line) for line in lines]
    possible = [
        any(c in line for c in "*?") and relative(path) and not os.path.lexists(path)
        for line, path in zip(lines, paths)
    ]
    if not any(possible):
        yield from (("", "", line) for line in lines)
        return

    prefix = os.fsdecode(git("rev-parse", "--show-prefix").removesuffix(b"\n"))
    commit = git(
        "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref or 'HEAD'}^{{commit}}",
        optional=True,
    )
    if not commit and (ref or not git("symbolic-ref", "--quiet", "HEAD", optional=True)):
        raise SelectionError("ref or HEAD does not name a readable commit")
    tip = commit.decode("ascii").strip() if commit else None
    index = set(records(git("ls-files", "-z")))
    tip_tree = tree(tip, prefix)
    tracked = index | tip_tree.keys()
    published_tree = tip_tree
    if ref:
        parent = git("rev-parse", "--verify", "--quiet", f"{tip}^1", optional=True)
        published_tree = tree(parent.decode("ascii").strip(), prefix) if parent else {}
    tracked |= published_tree.keys()
    possible = [
        expand and path.as_posix() not in tracked and (not ref or in_checkout(path))
        for expand, path in zip(possible, paths)
    ]
    if not any(possible):
        yield from (("", "", line) for line in lines)
        return
    if ref and not parent and git("rev-parse", "--is-shallow-repository") == b"true\n":
        raise SelectionError("a shallow clone may hide the first parent needed by files patterns with ref")

    regular = {"100644", "100755"}
    published = {p for p, mode in published_tree.items() if mode in regular}
    if ref:
        candidates = {p for p, mode in tip_tree.items() if mode in regular}
    else:
        candidates = index | set(records(git("ls-files", "-z", "--others", "--exclude-standard")))

    def is_available(name):
        return name in candidates and (ref or is_candidate(name))

    names = sorted(candidates | published, key=os.fsencode)
    matchers = {p: pattern(p) for p, expand in zip(paths, possible) if expand and p.name != "**"}
    literals = {p.as_posix() for p, expand in zip(paths, possible) if not expand}
    # Report these under the matching pattern, without opening a non-regular literal.
    unavailable_literals = {
        name for name in literals & published
        if any(match(name) for match in matchers.values()) and not is_available(name)
    }
    seen = literals - unavailable_literals
    for number, (line, path, expand) in enumerate(zip(lines, paths, possible), 1):
        if not expand:
            if path.as_posix() not in unavailable_literals:
                yield "", "", line
            continue
        if path.name == "**":
            yield f"Input {number}.", "** must be followed by a file name pattern", ""
            continue
        match = matchers[path]
        position = 0
        for name in names:
            if not match(name):
                continue
            available = is_available(name)
            if not available and name not in published:
                continue
            position += 1
            if name in seen:
                continue
            seen.add(name)
            if not available:
                problem = "previously published feed is missing or not a regular file"
            elif ref and not in_checkout(Path(name)):
                problem = "feed history would leave this checkout"
            else:
                problem = ""
            yield f"Input {number}, match {position}.", problem, name
        if position == 0:
            yield f"Input {number}.", "no feed matches in the candidate or published tree", ""


def main():
    lines = list(records(sys.stdin.buffer.read()))
    ref = os.environ.get("AUDIT_REF", "")
    previous_file = os.environ.get("AUDIT_PREVIOUS_FILE", "")
    listing = sys.argv[1:] == ["--list"]
    try:
        selection = (("", "", line) for line in lines) if previous_file else select(lines, ref)
        for number, (origin, problem, path) in enumerate(selection, 1):
            if listing:
                print(f"feed {number}: {path!r} {origin} {problem}".rstrip())
            else:
                for field in (origin, problem, path):
                    sys.stdout.buffer.write(os.fsencode(field) + b"\0")
    except (SelectionError, OSError, subprocess.SubprocessError) as exc:
        print(str(exc) if isinstance(exc, SelectionError) else "could not select feeds", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
