#!/usr/bin/env python3
"""work-state (`ws`, formerly wt-manager) — what am I in the middle of, and what is it costing me?

A read-only census of every git worktree on this machine: which are alive,
which are finished, which you forgot, and how much disk each one is holding.

Zero config, zero dependencies, no network unless `gh` is present and useful.
Never fetches unless you ask it to. Never deletes anything it cannot justify.
"""
from __future__ import annotations

import argparse
import calendar
import concurrent.futures as futures
import contextlib
import io
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

VERSION = "0.13.0"

# ─────────────────────────────────────────────────────────────────────────────
# Safety classification — the heart of `clean`.
#
# `git` tells us what is ignored. It does NOT tell us what is *disposable*.
# Ignored files are a mix of two very different things:
#
#   regenerable  — a build or install command reproduces it byte for byte
#   precious     — local-only config and secrets that exist NOWHERE else,
#                  not in git, not on a remote. Deleting one is real data loss
#                  and git cannot undo it.
#
# A tool that treats "ignored" as "safe to delete" will eventually eat someone's
# .env file and break a build in an app they never touched. So the default is:
# delete only what we affirmatively recognise as regenerable, report the rest,
# and never guess.
# ─────────────────────────────────────────────────────────────────────────────

REGENERABLE = {
    # JS / TS
    "node_modules", ".next", ".nuxt", ".turbo", ".svelte-kit", ".vite",
    ".parcel-cache", ".angular", ".astro", "bower_components",
    # generic build output
    "dist", "build", "out", "output", ".output", "coverage", ".nyc_output",
    # Rust / Go / Java / Kotlin
    "target", ".gradle", ".kotlin", "vendor",
    # Python
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
    ".ipynb_checkpoints", ".venv", "venv",
    # Apple
    "DerivedData", ".build", "Pods", ".swiftpm", "Carthage",
    # Dart / Flutter, PHP
    ".dart_tool", ".flutter-plugins", ".phpunit.cache",
    # misc caches
    ".cache", ".eslintcache", ".sass-cache",
}
# The rare entries in REGENERABLE that are legitimately regular files rather
# than directories. Everything else (`out`, `build`, `dist`, `target`, …) must
# be a real directory on disk before `clean` will touch it.
REGENERABLE_FILES = {".eslintcache"}
_BASE_REGENERABLE = frozenset(REGENERABLE)

# Names that are regenerable only when the directory has the shape of the
# artifact the name suggests. A name recognises a *class* of things that share
# a word, not the thing in front of you: `env/` is a Python virtualenv, and it
# is also where people keep a folder of environment secrets. The virtualenv
# has a `pyvenv.cfg`; the secrets folder does not. Without the shape, unknown.
SHAPED = {
    "env": lambda full: os.path.isfile(os.path.join(full, "pyvenv.cfg")),
}

# Output recognised by what is inside it, whatever the folder is called. A
# generator's own fingerprint is stronger evidence than any name: measured, a
# docs site kept `cargo doc` output in `site/public/api/` — 266MB that no name
# rule could safely claim, since `public` is source in most web projects.
SIGNATURES = {
    "rustdoc": ("static.files", "crates.js"),
}


# The Cache Directory Tagging spec (bford.info/cachedir): a folder holding a
# CACHEDIR.TAG that starts with this line declares everything inside it
# regenerable. Cargo tags every `target/`, and so do other build tools. It is
# the tool's own word, and it is what keeps a crate's test certificate, copied
# into `target/debug/build/*/out/` by a build script, from turning 62GB of
# Rust output into "unknown" that is neither counted nor cleaned.
CACHEDIR_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"


def cache_tagged(full: str) -> bool:
    try:
        with open(os.path.join(full, "CACHEDIR.TAG"), "rb") as f:
            return f.read(len(CACHEDIR_SIGNATURE)) == CACHEDIR_SIGNATURE
    except OSError:
        return False


_TOOL_IGNORE_NOTE = re.compile(r"(created|generated)\s+(automatically\s+)?by\b|automatically\s+(created|generated)", re.I)


def _owned_by_tool(folder: str) -> bool:
    """A self-ignoring folder a tool made: husky's `.husky/_`, or one whose
    `.gitignore` carries the tool's note ("Created by pytest automatically")."""
    parts = os.path.normpath(folder).split(os.sep)
    if len(parts) >= 2 and parts[-2:] == [".husky", "_"]:
        return True
    try:
        with open(os.path.join(folder, ".gitignore"), encoding="utf-8", errors="replace") as fh:
            return any(_TOOL_IGNORE_NOTE.search(l) for l in fh.read(4096).splitlines()
                       if l.lstrip().startswith("#"))
    except OSError:
        return False


def self_ignored(full: str) -> bool:
    """Whether a folder, or the lone folder it wraps, ignores all of itself.

    A tool that writes a folder of its own output and drops a `.gitignore`
    saying `*` into it is declaring, in git's own terms, that nothing inside
    is source: husky's `.husky/_`, pytest's and ruff's caches do exactly this.
    It is the same kind of evidence as CACHEDIR.TAG, written by the tool that
    will write the folder again. Measured: husky's hook shims were set aside
    as "files git cannot give back" on every web worktree deleted.
    """
    for _ in range(3):
        if not os.path.isdir(full) or os.path.islink(full):
            return False
        try:
            with open(os.path.join(full, ".gitignore"), encoding="utf-8", errors="replace") as fh:
                rules = [l.strip() for l in fh.read(4096).splitlines()
                         if l.strip() and not l.lstrip().startswith("#")]
            # `*` alone is also how a person keeps their own scratch folder
            # out of git. Only a tool's folder counts: husky's `_`, or one
            # whose ignore file says a tool made it (pytest, ruff, mypy do).
            if rules == ["*"] and (_owned_by_tool(full)):
                return True
        except OSError:
            pass
        try:
            inside = [e for e in os.scandir(full) if e.name != ".DS_Store"]
        except OSError:
            return False
        if len(inside) != 1 or not inside[0].is_dir(follow_symlinks=False):
            return False
        full = inside[0].path
    return False


# What a generator writes at the top of a file it owns. Read only from the
# first lines of a small text file: a person's notes that happen to say
# "generated" further down are not a generator's header.
_GENERATED_HEADER = re.compile(
    r"(auto-?generated|@generated|\bgenerated by\b|do not edit|should not be edited)", re.I)
# The header must sit in a code comment: a plan that opens "Generated by
# Claude after our call" is someone's only copy, and prose formats are never
# claimed at all, whatever their first lines say.
_COMMENT_LEAD = ("//", "#", "/*", "*", "--", ";", "<!--", "%")
_PROSE_SUFFIXES = (".md", ".markdown", ".txt", ".rst", ".adoc", ".org", ".rtf",
                   ".doc", ".docx", ".pages", ".pdf", ".csv", ".tsv", ".json", ".yaml", ".yml")
# Output a tool rewrites on every run, recognised by suffix: TypeScript's
# incremental build state is JSON with no room for a header.
REGENERABLE_SUFFIXES = (".tsbuildinfo",)
# Written by a generator beside files that carry its header, with no room for
# one of their own. Accepted only inside a folder whose other files all
# declare themselves generated, never alone.
_GENERATED_SIDECARS = (".modulemap",)


def declares_generated(path: str) -> bool:
    """Whether one plain file says, in its first lines, that a tool wrote it.
    Only the first kilobyte is read, so a 5MB generated binding costs the
    same as a one-line port file."""
    try:
        if os.path.islink(path) or not os.path.isfile(path):
            return False
        with open(path, "rb") as fh:
            head = fh.read(1024)
    except OSError:
        return False
    if b"\0" in head or path.lower().endswith(_PROSE_SUFFIXES):
        return False
    lines = head.decode("utf-8", "replace").splitlines()[:8]
    return any(l.lstrip().startswith(_COMMENT_LEAD) and _GENERATED_HEADER.search(l) for l in lines)


def _raise(error):
    raise error


def generated_output(full: str, limit: int = 2000) -> bool:
    """A file that declares itself generated, or a folder in which every file
    does (generated bindings, a setup hook's port file, `next-env.d.ts`).
    Ignored by git AND claimed by a generator is two independent signals that
    the next run of that generator gives it back. An unreadable or very large
    folder is not claimed."""
    if os.path.islink(full):
        return False
    if os.path.isfile(full):
        return full.endswith(REGENERABLE_SUFFIXES) or declares_generated(full)
    if not os.path.isdir(full):
        return False
    signed_files = sidecars = 0
    try:
        for parent, _dirs, files in os.walk(full, followlinks=False, onerror=_raise):
            for name in files:
                if name == ".DS_Store":
                    continue
                if signed_files + sidecars >= limit:
                    return False
                p = os.path.join(parent, name)
                if name.endswith(REGENERABLE_SUFFIXES) or declares_generated(p):
                    signed_files += 1
                elif name.endswith(_GENERATED_SIDECARS) and not os.path.islink(p):
                    sidecars += 1
                else:
                    return False
    except OSError:
        return False
    return signed_files > 0


def signed(full: str) -> bool:
    """Whether `full`, or the lone folder it wraps, carries a known generator's
    fingerprint. Wrappers count only when they hold nothing else: git reports
    `site/public/` whole once its only tracked file is gone, and the rustdoc
    output is the one folder inside it."""
    for _ in range(4):
        if not os.path.isdir(full) or os.path.islink(full):
            return False
        if any(all(os.path.exists(os.path.join(full, m)) for m in marks)
               for marks in SIGNATURES.values()):
            return True
        try:
            inside = [e for e in os.scandir(full) if e.name != ".DS_Store"]
        except OSError:
            return False
        if len(inside) != 1 or not inside[0].is_dir(follow_symlinks=False):
            return False
        full = inside[0].path
    return False


# Deliberately absent from both lists, so they fall to "unknown" and are kept:
#   .bundle    - `bundle config --local` writes private gem-server credentials there
#   .terraform - holds the current workspace name; deleting it silently moves
#                the next `plan` onto `default`
#   tmp        - people put things there on purpose

# Never removed automatically, even though git ignores them.
PRECIOUS_PATTERNS = [
    r"^\.env($|\..*)", r".*\.env$",
    r"^\.envrc$",
    r".*\.(pem|key|p12|pfx|jks|keystore|mobileprovision|cer|crt)$",
    r"^\.netrc$", r"^\.npmrc$", r"^\.yarnrc(\.yml)?$", r"^\.pypirc$",
    r"(^|.*[-_.])secret(s)?($|[-_.].*)", r"(^|.*[-_.])credential(s)?($|[-_.].*)",
    r"^local\.properties$",
    r"^service[-_]?account.*\.json$", r".*-key\.json$",
    r"^\.gradle\.properties$", r"^gradle\.properties$",
    r"^\.aws$", r"^\.ssh$", r"^\.gnupg$",
    r"^google-services\.json$", r"^GoogleService-Info\.plist$",
]
_BASE_PRECIOUS_RE = tuple(re.compile(p, re.I) for p in PRECIOUS_PATTERNS)
_PRECIOUS_RE = list(_BASE_PRECIOUS_RE)

# Collected non-fatal problems, surfaced in the footer. Silently degrading to
# "no PR data" would make every open PR look like un-offered local work, which is
# the exact inversion this tool exists to prevent.
NOTICES: List[Tuple[str, str, str]] = []

SAFE = "regenerable"
PRECIOUS = "precious"
UNKNOWN = "unknown"
# A tool's own output that comes back only when that tool runs again: a setup
# hook's port file, generated bindings, husky's hook shims. Not worth keeping
# when its folder is deleted, and not for `clean` to take from a live checkout
# either: without `.husky/_` git's hooks path points at nothing and the
# pre-commit checks stop running, silently, until the next install.
GENERATED = "generated"


def classify_ignored(name: str, root: Optional[str] = None) -> str:
    """Classify one ignored path. Conservative by construction.

    By basename alone when `root` is not given. With it, two things are also
    checked on disk: a shaped name must have its shape, and a regenerable
    directory must not hold a precious file anywhere beneath it. That second check
    exists because `git status --ignored=traditional` collapses a wholly-ignored
    directory to one line, so `dist/.env` is never listed — the only place it
    can be seen is from inside `dist/`, and a directory that hides a precious
    file is not one we recognise.
    """
    base = name.rstrip("/").split("/")[-1]
    for rx in _PRECIOUS_RE:
        if rx.match(base):
            return PRECIOUS
    full = os.path.join(root, name) if root else None
    if base in SHAPED:
        if full and SHAPED[base](full) and not precious_inside(full):
            return SAFE
        return UNKNOWN
    if base in REGENERABLE:
        if full:
            if os.path.islink(full):
                return UNKNOWN
            if not os.path.isdir(full) and base not in REGENERABLE_FILES:
                return UNKNOWN
            if precious_inside(full):
                return UNKNOWN
        return SAFE
    if full and (signed(full) or cache_tagged(full)) and not precious_inside(full):
        return SAFE
    if full and (self_ignored(full) or generated_output(full)) and not precious_inside(full):
        return GENERATED
    return UNKNOWN


def recognized_output(name: str, root: str) -> bool:
    """Whether the folder is known build output, before protected-file checks."""
    base = name.rstrip("/").split("/")[-1]
    full = os.path.join(root, name)
    if os.path.islink(full):
        return False
    is_reg = base in REGENERABLE and (os.path.isdir(full) or base in REGENERABLE_FILES)
    return (is_reg
            or (base in SHAPED and SHAPED[base](full)) or signed(full) or cache_tagged(full))


def record_ignored(w: Worktree, entry: str) -> str:
    # Finder litter is never user work to archive in `kept/`, nor a build cache.
    if entry.rstrip("/").split("/")[-1] == ".DS_Store":
        return "litter"
    kind = classify_ignored(entry, w.path)
    if kind == PRECIOUS:
        w.precious_hits.append(entry)
    elif kind == GENERATED:
        w.generated_paths.append(entry)
    elif kind == UNKNOWN:
        try:
            hidden = hidden_precious(w.path, entry)
        except OSError as e:
            # One worktree that cannot be read through is one worktree that
            # cannot be removed — not a scan that cannot finish. Raising here
            # ended every repo's refresh with "scan refused" whenever a build
            # deleted a folder mid-walk; the app showed an error instead of
            # fifty worktrees. The folder is kept whole and the worktree
            # refuses removal until a later scan reads it cleanly.
            w.uncertain = w.uncertain or str(e)
            w.unknown_paths.append(entry)
            return kind
        w.precious_hits.extend(hidden)
        # A known output folder with secrets needs those secrets archived,
        # not a backup of gigabytes that a build will recreate. Clean still
        # leaves the whole folder alone; only reap archives then removes it.
        if not hidden or not recognized_output(entry, w.path):
            w.unknown_paths.append(entry)
    return kind


# Folders of installed third-party packages. What is inside was published by
# someone else and comes back with an install, so a name that looks like a
# secret there is that package's source: measured, every pnpm store here held
# ~160 such names — `@aws-sdk/types/.../credentials.js`, Firebase's
# `user_credential.d.ts` — and walking into them turned every `node_modules`
# into "unknown" and its SDK files into "secrets" for reap to archive.
DEPENDENCY_STORES = {"node_modules", "bower_components", ".pnpm", "site-packages",
                     "vendor", "Pods", "Carthage",
                     # SwiftPM: Xcode's DerivedData/SourcePackages and `swift
                     # build`'s .build/checkouts. Measured: clerk-ios ships
                     # `fetch-1password-secrets.sh`, and one copy per
                     # DerivedData shielded 26GB of Xcode output.
                     "SourcePackages", "checkouts"}

# Built products. Xcode copies the provisioning profile into every signed
# bundle as `embedded.mobileprovision`; the original lives in Xcode's own
# store and the copy comes back with the next build. A key found inside a
# bundle is the bundle's, not the person's.
BUILT_BUNDLES = (".app", ".appex", ".framework", ".xctest", ".xcarchive", ".dSYM")


def precious_paths(full: str) -> List[str]:
    """All protected descendants, without following directory symlinks.

    An unreadable subtree is uncertain, not safe. Callers must preserve it.
    Protected directories are kept whole rather than inspecting their secrets.
    Dependency stores and tagged caches are looked into one level only: a
    `.env` someone dropped at the top of one is theirs; what the installer or
    build wrote below is not.
    """
    if not os.path.isdir(full) or os.path.islink(full):
        return []
    hits = []
    def unreadable(error):
        raise error
    top = os.path.basename(full.rstrip("/")) in DEPENDENCY_STORES or cache_tagged(full)
    for parent, dirs, files in os.walk(full, followlinks=False, onerror=unreadable):
        for name in dirs + files:
            if any(rx.match(name) for rx in _PRECIOUS_RE):
                hits.append(os.path.relpath(os.path.join(parent, name), full))
                if name in dirs:
                    dirs.remove(name)
        if top:
            break
        dirs[:] = [d for d in dirs if d not in DEPENDENCY_STORES and not d.endswith(BUILT_BUNDLES)]
    return sorted(hits)


def precious_inside(full: str) -> Optional[str]:
    """A protected descendant, or an uncertainty marker when inspection fails."""
    try:
        return next(iter(precious_paths(full)), None)
    except OSError:
        return "(unreadable subtree)"


def hidden_precious(root: str, entry: str) -> List[str]:
    try:
        return [os.path.join(entry.rstrip("/"), p)
                for p in precious_paths(os.path.join(root, entry))]
    except OSError as e:
        warn(f"could not inspect {os.path.join(root, entry)}: {e}")
        # Do not invent a file to copy. The unknown folder is kept whole;
        # an explicit discard must not bypass incomplete protection checks.
        raise OSError(f"cannot safely classify ignored folder {entry}") from e


# ─────────────────────────────────────────────────────────────────────────────
# Config — optional. Everything works with none of it.
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_CONFIG = {
    "roots": [],            # dirs to scan for repos; empty => current repo only
    "base": {},             # repo name -> base branch override (resolution rule 1)
    "stale_days": 14,
    "min_base_votes": 5,    # rule-3 confidence floor; an ABSOLUTE count, not a share
    # Before a delete review, ask each repo's remote what it has now (capped at
    # a few seconds), so "merged" and "on GitHub" are today's answer and not
    # the last fetch's. Off by default: the tool otherwise never fetches.
    "fetch_before_review": False,
    # When a folder is deleted and its branch merged or has nothing of its
    # own, delete the branch too. Off by default: a kept branch loses nothing.
    "delete_finished_branch": False,
    "regenerable": [],      # extra dir names treated as safe to delete
    "precious": [],         # extra regexes never deleted
    # Env keys a worktree setup hook writes per checkout (e.g. "PORT"): two
    # copies of an env file differing only in these are the same copy.
    "derived_keys": [],
}


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(base) / "wt-manager" / "config.json"


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    p = config_path()
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text()))
        except Exception as e:
            warn(f"ignoring unreadable config {p}: {e}")
    REGENERABLE.clear()
    REGENERABLE.update(_BASE_REGENERABLE)
    REGENERABLE.update(cfg.get("regenerable") or [])
    compiled = list(_BASE_PRECIOUS_RE)
    for pat in cfg.get("precious") or []:
        try:
            compiled.append(re.compile(pat, re.I))
        except re.error as e:
            warn(f"bad 'precious' regex {pat!r}: {e}")
    _PRECIOUS_RE[:] = compiled
    DERIVED_KEYS.clear()
    DERIVED_KEYS.update(k for k in (cfg.get("derived_keys") or []) if isinstance(k, str))
    return cfg


def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    """Write a private file atomically so concurrent readers/writers never see
    truncated JSON or world-readable permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, mode)
            stream.write(text)
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")
    d = Path(base) / "wt-manager"
    d.mkdir(parents=True, exist_ok=True)
    return d


# A cache file not touched in this long belongs to a repo no longer scanned -
# every live one is rewritten within its TTL, and the longest TTL is an hour.
_CACHE_MAX_AGE = 7 * 86400


def sweep_cache(now: Optional[float] = None) -> int:
    """Drop cache files nothing has touched in a week. Returns how many.

    A tool that reclaims other people's disk has to tidy its own. pr-*.json
    and unseen-* are written per repo and were never removed - not when the
    repo left the roots, not when it was deleted. Their names are hashes of
    the origin URL, so the only honest question is "has anything touched this
    lately", and a week is past every TTL by a wide margin. sizes.json and
    state.json prune their own entries on load instead.
    """
    now = now or time.time()
    gone = 0
    try:
        for f in cache_dir().iterdir():
            if not (f.name.startswith(("pr-", "unseen-", "repos-", "seenby-"))):
                continue
            try:
                if now - f.stat().st_mtime > _CACHE_MAX_AGE:
                    f.unlink()
                    gone += 1
            except OSError:
                pass
    except OSError:
        pass
    return gone


def clear_cache() -> Tuple[int, int]:
    """Remove every cache file. Returns (files, bytes). Config is not touched."""
    files = size = 0
    try:
        for f in cache_dir().iterdir():
            if f.is_file():
                try:
                    size += f.stat().st_size
                    f.unlink()
                    files += 1
                except OSError:
                    pass
    except OSError:
        pass
    return files, size


# ─────────────────────────────────────────────────────────────────────────────
# Shell
# ─────────────────────────────────────────────────────────────────────────────

def sh(args: Sequence[str], cwd: Optional[str] = None, timeout: int = 30,
       env: Optional[Dict[str, str]] = None) -> Tuple[int, str, str]:
    """`env` is an overlay on this process's environment, not a replacement:
    handing a subprocess a bare dict strips PATH, HOME and everything `gh`
    needs to find its own config."""
    try:
        p = subprocess.run(
            list(args), cwd=cwd, timeout=timeout,
            env=None if env is None else {**os.environ, **env},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, errors="replace",
        )
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    except FileNotFoundError:
        return 127, "", "not found"
    except OSError as e:
        return 126, "", str(e)


def git(args: Sequence[str], cwd: Optional[str] = None, gitdir: Optional[str] = None,
        timeout: int = 30) -> Tuple[int, str, str]:
    pre = ["git"]
    if gitdir:
        pre += ["--git-dir", gitdir]
    return sh(pre + list(args), cwd=cwd, timeout=timeout, env=GIT_ENV)


# Every git call here is a background read of someone else's checkout, and a
# coding agent may be committing in it at that moment. `git status` takes
# index.lock to write back refreshed stat data unless told not to; the agent's
# own `git add` then fails with "index.lock: File exists". This is git's own
# switch for exactly this caller: locks a command needs are still taken, the
# opportunistic ones are not.
GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


def warn(msg: str) -> None:
    print(f"{C.dim}ws: {msg}{C.off}", file=sys.stderr)


# ─────────────────────────────────────────────────────────────────────────────
# Colour — honoured only when it helps
# ─────────────────────────────────────────────────────────────────────────────

class C:
    enabled = False
    off = red = green = yellow = blue = magenta = cyan = dim = bold = ""

    @classmethod
    def setup(cls, force: Optional[bool] = None) -> None:
        on = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        if force is not None:
            on = force
        cls.enabled = on
        if on:
            cls.off, cls.bold, cls.dim = "\033[0m", "\033[1m", "\033[2m"
            cls.red, cls.green, cls.yellow = "\033[31m", "\033[32m", "\033[33m"
            cls.blue, cls.magenta, cls.cyan = "\033[34m", "\033[35m", "\033[36m"
        else:
            cls.off = cls.bold = cls.dim = ""
            cls.red = cls.green = cls.yellow = ""
            cls.blue = cls.magenta = cls.cyan = ""


# ─────────────────────────────────────────────────────────────────────────────
# Model
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class PR:
    number: int
    state: str              # OPEN | MERGED | CLOSED
    draft: bool
    checks: str             # passing | failing | pending | none
    review: str             # APPROVED | CHANGES_REQUESTED | REVIEW_REQUIRED | none
    url: str = ""           # so a client can open it without reconstructing it
    merged_at: str = ""     # ISO8601. "merged" is a claim; this is the evidence
    head_oid: str = ""      # the commit the forge merged. Names are reused; this is not
    author: str = ""
    title: str = ""
    base: str = ""          # the branch this PR targets: this branch's own base
    failing: List[str] = field(default_factory=list)   # failing check names, raw
    distinct_failing: List[str] = field(default_factory=list)  # minus repo baseline
    endemic: List[str] = field(default_factory=list)   # failing repo-wide, not yours
    viewer: str = ""                # gh login that read this PR
    viewer_review_state: str = ""   # APPROVED | COMMENTED | CHANGES_REQUESTED | ""
    viewer_reviewed_at: str = ""    # ISO8601 submittedAt of viewer's latest review
    viewer_rerequested: bool = False
    last_commit_at: str = ""        # ISO8601 latest commit timestamp on the PR
    review_done: bool = False       # viewer reviewed, not re-requested, no commit pushed after


@dataclass
class Worktree:
    repo: str
    path: str
    branch: Optional[str]
    primary: bool
    base: str
    base_source: str
    repo_id: str = ""       # common Git directory, not the display name
    ahead: int = 0
    behind: int = 0
    staged: int = 0
    unstaged: int = 0
    untracked: int = 0
    # Of the staged and unstaged changes, the ones that delete a tracked file.
    # Git still holds every one of them, so removing the worktree loses
    # nothing: a checkout with 724 files gone from disk read "724 uncommitted"
    # and sat at the top of the risk card with nothing in it to lose.
    deleted: int = 0
    last_commit: int = 0
    age_days: int = 0
    unpushed: int = 0
    # Of those, the ones you wrote. A review checkout of a colleague's PR
    # holds their commits, often an old version of a PR that has since moved
    # on the forge; counting them as your work at risk put two review
    # checkouts at the top of "at risk" with 23 commits nobody here wrote.
    # `unpushed` stays the whole count: `reap` refuses on it either way.
    unpushed_mine: int = 0
    # The subjects of the commits that exist only here, newest first, capped.
    # The count alone tells you something is at stake and not what: to find
    # out you had to open a terminal, which is the tool handing back the
    # question it just raised.
    solo_log: List[str] = field(default_factory=list)
    is_base: bool = False
    landed: bool = False    # HEAD is inside the commit a merged PR landed; see landed()
    pr: Optional[PR] = None
    pr_activity: Optional[PR] = None
    status: str = "?"
    size_kb: int = -1
    reclaim_kb: int = -1
    precious_hits: List[str] = field(default_factory=list)
    reclaim_paths: List[str] = field(default_factory=list)
    unknown_paths: List[str] = field(default_factory=list)
    generated_paths: List[str] = field(default_factory=list)
    ignored_scanned: bool = False
    unknown_kb: int = -1
    locked: str = ""
    has_submodules: bool = False
    # When the folder was made and when its HEAD last moved, from git's own
    # bookkeeping for the worktree. The last commit says nothing about either:
    # a worktree cut a minute ago from a base whose tip is a month old has a
    # month-old "last commit" and is the newest thing on the machine.
    created: int = 0
    head_moved: int = 0
    # A process has its working directory inside the folder right now.
    in_use: bool = False
    # Which tool's convention the folder follows: "claude", "codex" or "".
    origin: str = ""
    # Why the ignored files here could not all be inspected, if they could not.
    # Removal is refused outright: no override, since what was not read cannot
    # have been set aside.
    uncertain: str = ""
    # Non-empty when GitHub/forge PR data could not be read completely for this
    # repo (offline, auth failure, rate limit, or 100-PR cap). Unknown is never safe.
    pr_unknown: str = ""
    # Commits on this checkout (base..HEAD) authored by the viewer, checked for
    # colleague PR review checkouts so co-authored branches stay protected.
    my_commits: int = 0

    @property
    def dirty(self) -> int:
        return self.staged + self.unstaged + self.untracked

    @property
    def clean(self) -> bool:
        return self.dirty == 0

    @property
    def would_lose(self) -> int:
        """Uncommitted changes that exist nowhere else: everything but deletions."""
        return self.dirty - self.deleted

    @property
    def name(self) -> str:
        return self.branch or "(detached)"


# ─────────────────────────────────────────────────────────────────────────────
# Discovery
#
# A repo is identified by its git *common dir*, never by a directory path:
# the same repo is reachable from its main checkout and from every worktree,
# and on a case-insensitive filesystem (macOS by default) the same repo is
# reachable under several spellings of the same path. Canonicalising here is
# what stops one worktree being counted twice.
# ─────────────────────────────────────────────────────────────────────────────

def common_dir(path: str) -> Optional[str]:
    rc, out, _ = git(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=path)
    if rc != 0 or not out:
        return None
    try:
        return str(Path(out).resolve())
    except OSError:
        return out


_REPO_SCAN_TTL = 3600     # repos are created and deleted in hours, not seconds


def find_repos(roots: Sequence[str], max_depth: int = 3) -> List[str]:
    """Every distinct repo under the given roots, as canonical common dirs.

    Cached: walking two roots costs about two seconds and returns the same
    answer all day. Paid on every invocation it is a quarter of the runtime,
    and it is the part of the work least likely to have changed.
    """
    key = hashlib.sha1("|".join(sorted(roots)).encode()).hexdigest()[:16]
    ck = cache_dir() / f"repos-{key}.json"
    if _REPO_SCAN_TTL > 0 and ck.exists() and (time.time() - ck.stat().st_mtime) < _REPO_SCAN_TTL:
        try:
            cached = json.loads(ck.read_text())
            # A repo that has since been deleted would otherwise be reported as
            # an empty one rather than as gone.
            live = [c for c in cached if os.path.isdir(c)]
            if len(live) == len(cached):
                return live
        except Exception:
            pass
    seen: Dict[str, str] = {}
    for root in roots:
        r = Path(os.path.expanduser(root))
        if not r.is_dir():
            continue
        stack = [(r, 0)]
        while stack:
            d, depth = stack.pop()
            try:
                entries = list(d.iterdir())
            except (PermissionError, OSError):
                continue
            if any(e.name == ".git" for e in entries):
                cd = common_dir(str(d))
                if cd:
                    seen.setdefault(cd.lower(), cd)
                # a repo's own subdirs can still hold nested repos, so keep walking
            if depth < max_depth:
                for e in entries:
                    if e.is_dir() and not e.is_symlink() and e.name not in (
                        ".git", "node_modules", "target", "DerivedData", ".build",
                    ):
                        stack.append((e, depth + 1))
    found = sorted(seen.values())
    try:
        _atomic_write(ck, json.dumps(found))
    except OSError:
        pass
    return found


class NotConfigured(Exception):
    """No roots, and not run from inside a repo. A state, not a failure."""


# The folders people actually keep code in, in the order worth trying. Not a
# preference — a list of conventions, and the machine settles it by having
# repos in one of them or not.
HOME_DIRS = ("dev", "Developer", "Projects", "projects", "src", "code",
             "work", "repos", "git", "Documents/GitHub", "go/src")


def discover_roots(max_roots: int = 4) -> List[Tuple[str, int]]:
    """Where this machine keeps its repositories, with how many are in each.

    The tool has exactly one setting that matters, and it can answer it
    itself: measured here, the conventional folders resolve in under a second
    and a full sweep of `$HOME` at depth three takes about two. A question a
    program can answer in a second is not a question worth a wizard.

    Conventional names first. Only if none of them holds a repo does it look
    at everything under `$HOME`, and then it reports the *folders* the repos
    are in rather than `$HOME` itself — pointing the tool at a home directory
    would make every later scan walk it.
    """
    home = Path.home()
    named = []
    for d in HOME_DIRS:
        root = home / d
        if not root.is_dir():
            continue
        n = len(find_repos([str(root)]))
        if n:
            named.append((str(root), n))
    if named:
        return sorted(named, key=lambda t: -t[1])[:max_roots]

    groups: Dict[str, int] = {}
    # Against the resolved home. `find_repos` reports git's own common dir,
    # which is realpath'd, and on macOS `/var` is a symlink to `/private/var`
    # — so a home under either spelling fails `relative_to` and every repo is
    # silently dropped. Two spellings of one directory is the normal case, not
    # the odd one.
    real = Path(os.path.realpath(home))
    for gitdir in find_repos([str(home)]):
        try:
            rel = Path(os.path.realpath(gitdir)).relative_to(real)
        except ValueError:
            continue
        # The folder the repo sits in, not the repo and not the home dir.
        top = str(real / rel.parts[0]) if len(rel.parts) > 1 else str(real)
        groups[top] = groups.get(top, 0) + 1
    return sorted(groups.items(), key=lambda t: -t[1])[:max_roots]


def write_roots(roots: Sequence[str]) -> Path:
    """Set `roots`, keeping whatever else is already in the file."""
    p = config_path()
    cfg = dict(DEFAULT_CONFIG)
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text()))
        except (OSError, ValueError):
            pass            # an unreadable config is replaced, not inherited
    cfg["roots"] = list(dict.fromkeys(os.path.realpath(os.path.expanduser(str(r)))
                                     for r in roots))
    p.parent.mkdir(parents=True, exist_ok=True)
    # A crash between truncating and writing the config must not erase the
    # user's watched folders. Keep the temporary file private as paths can be
    # sensitive, then replace the old config in one filesystem operation.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=p.parent,
                                         prefix=".config-", delete=False) as stream:
            temporary = Path(stream.name)
            os.chmod(temporary, 0o600)
            stream.write(json.dumps(cfg, indent=2) + "\n")
        os.replace(temporary, p)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return p


def parse_worktree_list(porcelain: str) -> List[Tuple[str, Optional[str]]]:
    out: List[Tuple[str, Optional[str]]] = []
    path: Optional[str] = None
    branch: Optional[str] = None
    detached = False
    for line in porcelain.splitlines() + [""]:
        if line.startswith("worktree "):
            path, branch, detached = line[9:], None, False
        elif line.startswith("branch "):
            branch = line[7:].replace("refs/heads/", "", 1)
        elif line.strip() == "detached":
            detached = True
        elif line == "" and path:
            out.append((path, None if detached else branch))
            path, branch, detached = None, None, False
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Base resolution
#
# Getting this wrong makes ahead/behind wrong, which makes status wrong, which
# makes the whole tool a lying instrument. So: four rules, first that succeeds,
# and whichever wins is DISPLAYED. A base you can see is a base you can correct.
# ─────────────────────────────────────────────────────────────────────────────

_base_cache: Dict[Tuple[str, str], Tuple[str, str]] = {}


def resolve_base(gitdir: str, repo: str, branch: Optional[str], cfg: dict,
                 pr_bases: Optional[Counter], pr_base: str = "") -> Tuple[str, str]:
    """Memoised per (repo, branch, PR target). Rules 1, 4 and 5 are repo-wide;
    rules 0 and 2 can differ per branch."""
    key = (gitdir, branch or "", pr_base)
    if key not in _base_cache:
        _base_cache[key] = _resolve_base(gitdir, repo, branch, cfg, pr_bases, pr_base)
    return _base_cache[key]


def _resolve_base(gitdir: str, repo: str, branch: Optional[str], cfg: dict,
                  pr_bases: Optional[Counter], pr_base: str = "") -> Tuple[str, str]:
    # 0. the branch's own open PR. Every other rule guesses what this branch
    #    will merge into; the PR says so. Measured: a sprint branch whose PR
    #    targets `beta` was read as +0/-56 against the repo's newer sprint
    #    branch — the modal vote — which is the base of other branches, not
    #    of this one. A stacked PR is measured against the branch below it,
    #    which is exactly the work the PR contains.
    forge = base_remote(gitdir)
    if pr_base:
        ref = f"{forge}/{pr_base}"
        if ref_exists(gitdir, ref):
            return ref, "pr"

    # 1. explicit override
    override = (cfg.get("base") or {}).get(repo)
    if override:
        ref = override if "/" in override else f"{forge}/{override}"
        if ref_exists(gitdir, ref):
            return ref, "config"
        if ref_exists(gitdir, override):
            return override, "config"

    # 2. the branch's own configured upstream, when it names a shared base
    #    branch (e.g. stacked on `develop`/`beta`/`main`), not a colleague's
    #    PR feature branch checked out under a local review branch name.
    if branch:
        _, merge, _ = git(["config", "--get", f"branch.{branch}.merge"], gitdir=gitdir)
        _, remote, _ = git(["config", "--get", f"branch.{branch}.remote"], gitdir=gitdir)
        up = merge.replace("refs/heads/", "", 1) if merge else ""
        if up and up != branch and remote:
            default, _ = repo_facts(gitdir)
            default_short = default.split("/", 1)[-1] if default else ""
            known_base = (
                up in ("main", "master", "develop", "dev", "trunk", "staging", "beta", "canary", "next")
                or up.startswith(("release/", "releases/"))
                or (bool(default_short) and up == default_short)
                or (bool(pr_bases) and up in pr_bases)
            )
            if known_base:
                ref = f"{remote}/{up}"
                if ref_exists(gitdir, ref):
                    return ref, "upstream"

    # 3. the most common base among the repo's OPEN prs.
    #
    #    Guarded by an absolute vote count, never a share. Measured: the correct
    #    base for a busy repo won with only 52% of the vote, so any "clear
    #    majority" threshold rejects the right answer and falls back to a wrong
    #    one. What distinguishes signal from noise here is how many PRs agree,
    #    not what fraction of them did.
    if pr_bases:
        top, votes = pr_bases.most_common(1)[0]
        if votes >= int(cfg.get("min_base_votes", 5)):
            ref = f"{forge}/{top}"
            if ref_exists(gitdir, ref):
                return ref, f"prs({votes})"

    # 4. the remote's default branch
    default, _ = repo_facts(gitdir)
    if default:
        return f"{forge}/{default}", "origin/HEAD"

    for guess in (f"{forge}/main", f"{forge}/master"):
        if ref_exists(gitdir, guess):
            return guess, "guess"

    # 5. a repo with no remote at all. There is nothing to be behind and no
    #    forge to merge into, so its own main branch is the only base there can
    #    be. Without this the main checkout of every local-only repo read as
    #    "your move", unresolved, beside "2 unpushed" — true of every commit
    #    in a repo that has nowhere to push to.
    if not git(["remote"], gitdir=gitdir)[1]:
        for local in ("main", "master", "trunk"):
            if ref_exists(gitdir, "refs/heads/" + local):
                return local, "local"
    return "", "unresolved"


_repo_facts: Dict[str, Tuple[str, str, str]] = {}


def repo_facts(gitdir: str) -> Tuple[str, str]:
    """(default branch, remote url) for a repo, asked once.

    Both were being asked per *worktree*, and a repo here has up to nineteen.
    The answer cannot differ between them — they share one common dir — so the
    extra calls were pure repetition: two thirds of every refresh's subprocesses.
    """
    return _facts(gitdir)[:2]


def base_remote(gitdir: str) -> str:
    """The remote a repo's work merges into: `origin`, unless another remote
    is plainly the live one.

    Measured: a repo had moved to a `github` remote and kept the `origin` it
    started on, unfetched for months. Every base rule found the frozen
    `origin/main`, so each merged worktree read as 100-200 commits ahead,
    stale, and could not be removed. What told the two apart is that only
    the live remote knew its default branch: a clone sets `<remote>/HEAD`,
    and a remote nobody fetches from never gets one.
    """
    return _facts(gitdir)[2]


def _facts(gitdir: str) -> Tuple[str, str, str]:
    if gitdir not in _repo_facts:
        rc, out, _ = git(["remote"], gitdir=gitdir)
        remotes = out.split() if rc == 0 else []

        def head(r: str) -> str:
            rc, out, _ = git(["symbolic-ref", "-q", f"refs/remotes/{r}/HEAD"], gitdir=gitdir)
            return out.replace(f"refs/remotes/{r}/", "", 1) if rc == 0 and out else ""

        remote = "origin" if "origin" in remotes or not remotes else remotes[0]
        default = head(remote)
        if not default:
            for r in remotes:
                if r != remote and head(r):
                    remote, default = r, head(r)
                    break
        _, url, _ = git(["remote", "get-url", remote], gitdir=gitdir)
        _repo_facts[gitdir] = (default, url, remote)
    return _repo_facts[gitdir]


_ref_cache: Dict[Tuple[str, str], bool] = {}


def ref_exists(gitdir: str, ref: str) -> bool:
    key = (gitdir, ref)
    if key not in _ref_cache:
        rc, _, _ = git(["rev-parse", "--verify", "-q", ref + "^{commit}"], gitdir=gitdir)
        _ref_cache[key] = rc == 0
    return _ref_cache[key]


# ─────────────────────────────────────────────────────────────────────────────
# Pull requests
# ─────────────────────────────────────────────────────────────────────────────

def rollup_verdict(rollup) -> Tuple[str, List[str]]:
    """Reduce a statusCheckRollup to a verdict plus the names that failed."""
    if not rollup:
        return "none", []
    failing, pending, total = [], False, 0
    for c in rollup:
        total += 1
        state = c.get("conclusion") or c.get("state")
        name = c.get("name") or c.get("context") or "?"
        if state in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED"):
            failing.append(name)
        elif state in ("PENDING", "IN_PROGRESS", "QUEUED", "EXPECTED", None):
            pending = True
    if failing:
        return "failing", failing
    if pending:
        return "pending", []
    return ("passing", []) if total else ("none", [])


# ─────────────────────────────────────────────────────────────────────────────
# GitHub accounts
#
# `gh` answers for whichever account is *active* and for no other. Anyone signed
# in to two — a work identity and a personal one being the common pair — gets
# "not visible to the active account" for every repo belonging to the other.
# On this machine that was sixteen repos of twenty-seven, and the notice read
# as a permissions problem when the truth was that the tool was asking the
# wrong account. A count that is right about half your work looks exactly like
# a count that is right, which is the failure this section exists to end.
#
# The token is passed as GH_TOKEN rather than by switching the active account:
# switching is global, persistent, and would change what every other terminal
# on the machine sees. A tool that reads your repos must not reconfigure them.
# ─────────────────────────────────────────────────────────────────────────────

Account = Tuple[str, str]        # (login, host)

_accounts: Optional[List[Account]] = None
_tokens: Dict[Account, Optional[str]] = {}
# Repos are scanned on up to sixteen threads, and both caches above are filled
# by whichever thread arrives first while the rest are already running. See
# gh_accounts() for what that cost before there was a lock here.
_account_lock = threading.Lock()


def gh_accounts() -> List[Account]:
    """Every healthy account `gh` knows about, active first.

    An older `gh` without `auth status --json` returns an empty list, which
    means "ask the way we always did" — the caller then runs with no token
    overlay at all and the behaviour is exactly what it was before any of this.
    An empty list is never "you have no accounts".
    """
    global _accounts
    with _account_lock:
        if _accounts is not None:
            return _accounts
        _accounts = _read_accounts()
        return _accounts


def _read_accounts() -> List[Account]:
    """Ask `gh`. Called once, under the lock, and never publishes half of it.

    This used to assign `_accounts = []` on entry and fill it in at the end,
    with a `gh auth status` subprocess — about 200ms — in between. Every one of
    the other fifteen scan threads arriving in that window saw a non-None
    `_accounts` and took the empty list, which `accounts_for` turns into
    `[None]`: no token overlay, so the call runs as whichever account `gh` has
    active. For a repo only the *other* account can see that is "Could not
    resolve to a Repository", which is exactly the string that marks a repo
    unseen for the next fifteen minutes.

    Measured before the lock: fifteen of sixteen threads took the empty list,
    and seventeen readable repos out of twenty-seven were reported invisible.
    The multi-account support worked perfectly in every serial test and was
    defeated on almost every repo in the run that matters.

    The sentinel is what made it silent. An empty list already meant something
    — "an older `gh`, ask the way we always did" — so the half-built value was
    indistinguishable from a legitimate answer, and nothing anywhere could
    tell them apart.
    """
    if not have("gh"):
        return []
    rc, out, _ = sh(["gh", "auth", "status", "--json", "hosts"], timeout=10)
    if rc != 0 or not out:
        return []
    try:
        hosts = json.loads(out).get("hosts", {})
    except json.JSONDecodeError:
        return []
    found: List[Tuple[bool, str, str]] = []
    for host, entries in hosts.items():
        for e in entries or []:
            # Anything other than a reported success is skipped: an unfamiliar
            # state is not evidence of a working token, and spending a round
            # trip to find that out is the cost this whole section avoids.
            if e.get("state") != "success" or not e.get("login"):
                continue
            found.append((bool(e.get("active")), host, str(e["login"])))
    # Active first, then stable: `gh`'s own order is unspecified, and an order
    # that changes between runs makes the cached per-repo answer churn.
    found.sort(key=lambda t: (not t[0], t[1].lower(), t[2].lower()))
    return [(login, host) for _, host, login in found]


def account_token(acct: Account) -> Optional[str]:
    """The token for one account, fetched once however many threads ask.

    Held for the fetch, not only for the dictionary write: sixteen threads
    that each miss the cache are sixteen `gh auth token` subprocesses for one
    answer, and the wrong half of that race is a thread proceeding with no
    token at all.
    """
    login, host = acct
    with _account_lock:
        if acct not in _tokens:
            rc, out, _ = sh(["gh", "auth", "token", "--user", login,
                             "--hostname", host], timeout=10)
            _tokens[acct] = out if rc == 0 and out else None
        return _tokens[acct]


def gh_env(acct: Optional[Account]) -> Optional[Dict[str, str]]:
    """The environment that makes `gh` speak as `acct`, or None for "as it is"."""
    if acct is None:
        return None
    token = account_token(acct)
    if token is None:
        return None
    return {"GH_TOKEN": token, "GH_HOST": acct[1]}


def origin_owner(origin: str) -> str:
    """The `owner` of `github.com/owner/repo`, from either URL form."""
    m = re.search(r"github\.com[:/]+([^/]+)/", origin or "")
    return m.group(1) if m else ""


def _seen_by_file(origin: str) -> Path:
    key = hashlib.sha1(("seenby:" + origin).encode()).hexdigest()[:16]
    return cache_dir() / f"seenby-{key}"


_SEEN_BY_TTL = 6 * 3600     # an account's *visibility* of a repo changes when
                            # you are added to it, which is a rare event; the
                            # cost of being wrong is one wasted call


def remembered_account(origin: str) -> Optional[Account]:
    """Which account answered for this repo last time.

    Without this, a machine with two accounts pays an extra failed round trip
    per repo per run, forever. With it, the probe is paid once.
    """
    f = _seen_by_file(origin)
    if not f.exists() or (time.time() - f.stat().st_mtime) >= _SEEN_BY_TTL:
        return None
    try:
        login, _, host = f.read_text().strip().partition("\t")
    except OSError:
        return None
    acct = (login, host)
    return acct if acct in gh_accounts() else None


def remember_account(origin: str, acct: Account) -> None:
    try:
        _atomic_write(_seen_by_file(origin), f"{acct[0]}\t{acct[1]}")
    except OSError:
        pass


def accounts_for(origin: str) -> List[Optional[Account]]:
    """The accounts to try for this repo, best guess first.

    Three rules, and the first two mean the usual case costs one call:

    1. whichever account answered for this repo before;
    2. the account whose login *is* the repo's owner — `samiesmilz/AIGovSpec`
       is almost certainly readable by `samiesmilz` and by nobody else;
    3. everything else in `gh`'s order, active first.

    `[None]` when `gh` cannot list accounts: one attempt, unmodified, which is
    the behaviour this tool had before it knew accounts existed.
    """
    accts = gh_accounts()
    if len(accts) <= 1:
        return [None]
    order: List[Account] = []
    for candidate in (remembered_account(origin),):
        if candidate:
            order.append(candidate)
    owner = origin_owner(origin).lower()
    for a in accts:
        if a[0].lower() == owner and a not in order:
            order.append(a)
    for a in accts:
        if a not in order:
            order.append(a)
    return list(order)


UNRESOLVED = "Could not resolve to a Repository"


def gh_json(args: Sequence[str], workdir: str, origin: str,
            timeout: int = 45) -> Tuple[int, str, str, Optional[Account]]:
    """Run a `gh` query as whichever signed-in account can see this repo.

    Returns the first account that does not answer "no such repository". A
    repo genuinely nobody can see costs one call per account, once, and is
    then remembered as unseen — the alternative is a tool that reports half
    your work and looks certain about it.
    """
    last: Tuple[int, str, str] = (1, "", "no account tried")
    for acct in accounts_for(origin):
        rc, out, err = sh(list(args), cwd=workdir, timeout=timeout, env=gh_env(acct))
        if rc == 0:
            if acct is not None:
                remember_account(origin, acct)
            return rc, out, err, acct
        last = (rc, out, err)
        # Try another account when this one cannot see the repo, lacks SAML/auth,
        # or hit its own rate limit. Only stop early on timeouts or offline/DNS
        # failures that affect every account alike.
        low = err.lower()
        retryable = (UNRESOLVED in err or "403" in low or "401" in low
                     or "saml" in low or "rate limit" in low or "not accessible" in low
                     or "unauthorized" in low or "authentication" in low)
        if rc == 124 or not retryable:
            break
    return last[0], last[1], last[2], None


_UNSEEN_TTL = 900        # long enough to stop re-asking, short enough to notice
                         # an account switch within a coffee break


def _unseen_file(origin: str) -> Path:
    """Keyed by the accounts that were asked, not by the repo alone.

    The marker means "nobody we can ask can see this", and *who we can ask*
    changes the moment you `gh auth login`. Keying on the repo alone leaves a
    refusal recorded against a question that is no longer the one being asked:
    when this file's meaning widened from one account to all of them, every
    repo the second account could see went on being reported invisible,
    because a marker written by the old code still answered for the new.

    Folding the account list into the key retires those markers automatically
    and — more usefully — makes signing in to another account re-ask every
    repo that had given up, which is exactly what someone who just signed in
    expects to happen.
    """
    who = ",".join(sorted(login for login, _ in gh_accounts()))
    key = hashlib.sha1(f"unseen:{who}:{origin}".encode()).hexdigest()[:16]
    return cache_dir() / f"unseen-{key}"


def known_unseen(origin: str) -> bool:
    """Whether this repo already refused to resolve recently, for *every*
    account signed in.

    Ten of the repos on this machine are invisible to all of them — never
    pushed, or deleted on the forge — and each one costs a round trip per
    account to be told so again. Remembering the refusal is most of the time
    the tool used to spend waiting.
    """
    f = _unseen_file(origin)
    return f.exists() and (time.time() - f.stat().st_mtime) < _UNSEEN_TTL


def mark_unseen(origin: str) -> None:
    try:
        _atomic_write(_unseen_file(origin), "")
    except OSError:
        pass


# Long enough that repeated runs in one sitting are free, short enough that the
# app's five-minute refresh always fetches rather than re-reading itself. At 60s
# almost every run missed, which is why the runtime swung between 5 and 13
# seconds for no visible reason.
PR_TTL = 180
_forge_incomplete: Dict[str, str] = {}
_open_prs_by_oid: Dict[str, Dict[str, PR]] = {}
_forge_lock = threading.Lock()
_viewer_cache: Dict[str, str] = {}
_viewer_lock = threading.Lock()


def viewer_for(origin: str, workdir: str, acct: Optional[Account] = None) -> str:
    """Resolve the GitHub login that owns the `gh` view of this repo."""
    if acct and acct[0]:
        return acct[0]
    seen = remembered_account(origin) if origin else None
    if seen and seen[0]:
        return seen[0]
    accounts = gh_accounts()
    if accounts:
        return accounts[0][0]
    key = origin or workdir
    with _viewer_lock:
        if key in _viewer_cache:
            return _viewer_cache[key]
    rc, out, _ = sh(["gh", "api", "user", "--jq", ".login"], cwd=workdir, timeout=10)
    login = out.strip() if rc == 0 else ""
    with _viewer_lock:
        _viewer_cache[key] = login
    return login


def is_forge_origin(origin: str) -> bool:
    """True when `origin` points at GitHub or any host configured in `gh`."""
    if not origin:
        return False
    low = origin.lower()
    if "github.com" in low:
        return True
    hosts = {host.lower() for _, host in gh_accounts() if host}
    return any(h in low for h in hosts)


def _set_forge_incomplete(gitdir: str, reason: str) -> None:
    with _forge_lock:
        if reason:
            _forge_incomplete[gitdir] = reason
        else:
            _forge_incomplete.pop(gitdir, None)


def fetch_prs(workdir: str, gitdir: str, ttl: int = PR_TTL) -> Tuple[Dict[str, PR], Counter, Counter, int]:
    """One batched call per repo — it answers both "what is the state of my
    PRs" and "what do this repo's PRs actually target". Open PRs only.

    Asking for --state all together with statusCheckRollup returns HTTP 504 on a
    busy repo: the rollup fans out to every check run of every PR, and closed PRs
    make that set unbounded. We never need it — whether work landed is answered
    by git, locally and for free.
    """
    _set_forge_incomplete(gitdir, "")
    with _forge_lock:
        _open_prs_by_oid.pop(gitdir, None)
    origin = repo_facts(gitdir)[1]
    expects_forge = is_forge_origin(origin)
    if not have("gh"):
        if expects_forge:
            _set_forge_incomplete(gitdir, "gh CLI unavailable — cannot check PRs")
        return {}, Counter(), Counter(), 0
    if expects_forge and known_unseen(origin):
        NOTICES.append(("unseen", Path(workdir).name, "not visible to any signed-in account"))
        _set_forge_incomplete(gitdir, "repo not visible to signed-in GitHub accounts")
        return {}, Counter(), Counter(), 0

    # Salted with `open:v3:` so cache files written before review fields and
    # per-reviewed-PR commit timestamps existed are never misdecoded.
    key = hashlib.sha1(("open:v3:" + (origin or workdir)).encode()).hexdigest()[:16]
    ck = cache_dir() / f"pr-{key}.json"
    if ttl > 0 and ck.exists() and (time.time() - ck.stat().st_mtime) < ttl:
        try:
            cached = json.loads(ck.read_text())
            if isinstance(cached, dict) and isinstance(cached.get("rows"), list):
                rows = cached["rows"]
                viewer = str(cached.get("viewer") or "")
            elif isinstance(cached, list):
                rows = cached
                viewer = viewer_for(origin, workdir)
            else:
                raise ValueError("unexpected cache shape")
            if len(rows) >= 100:
                _set_forge_incomplete(gitdir, "open PR list capped at 100")
            prs, bases, failure_rate, total = decode_prs(rows, viewer=viewer, gitdir=gitdir)
            return prs, bases, failure_rate, total
        except Exception:
            pass

    # Do NOT request `commits` on the 100-PR list: `gh` expands it to
    # `pullRequests(100) -> commits(100) -> authors(100)` = 1,000,000 nodes,
    # exceeding GitHub's 500,000 GraphQL node limit. Instead, fetch `commits`
    # below only for the handful of colleague PRs the viewer has reviewed.
    rc, out, err, acct = gh_json([
        "gh", "pr", "list", "--limit", "100", "--state", "open", "--json",
        "headRefName,headRefOid,baseRefName,number,state,isDraft,statusCheckRollup,"
        "reviewDecision,url,author,title,latestReviews,reviews,reviewRequests",
    ], workdir, origin)
    if rc != 0 or not out:
        if expects_forge:
            detail = (err or "no response").splitlines()[0]
            # "no account can see this repo" is one condition about the
            # session, not one problem per repo. Tagged so the footer can
            # collapse it — and it now means every signed-in account was
            # asked, not merely the active one.
            kind = "unseen" if UNRESOLVED in detail else "other"
            if kind == "unseen":
                mark_unseen(origin)
            NOTICES.append((kind, Path(workdir).name, detail[:100]))
            _set_forge_incomplete(gitdir, "could not check GitHub PRs")
        return {}, Counter(), Counter(), 0
    try:
        rows = json.loads(out)
    except json.JSONDecodeError:
        if expects_forge:
            NOTICES.append(("other", Path(workdir).name, "unreadable pull request data"))
            _set_forge_incomplete(gitdir, "could not read GitHub PR data")
        return {}, Counter(), Counter(), 0

    viewer = viewer_for(origin, workdir, acct=acct)
    if viewer:
        vlow = viewer.lower()
        for row in rows:
            if not isinstance(row, dict) or "commits" in row:
                continue
            author = ((row.get("author") or {}).get("login") or "").lower()
            if not author or author == vlow:
                continue
            # Only fetch commit timestamps for colleague PRs this viewer actually reviewed.
            reviewed_by_me = any(
                isinstance(rv, dict)
                and ((rv.get("author") or {}).get("login") or "").lower() == vlow
                and str(rv.get("state") or "").upper() in SUBMITTED_REVIEW_STATES
                for bucket in (row.get("reviews") or [], row.get("latestReviews") or [])
                for rv in bucket
            )
            if not reviewed_by_me:
                continue
            num = row.get("number")
            if not isinstance(num, int):
                continue
            crc, cout, _, _ = gh_json(["gh", "pr", "view", str(num), "--json", "commits"],
                                      workdir, origin, timeout=20)
            if crc == 0 and cout:
                try:
                    parsed = json.loads(cout)
                    if isinstance(parsed, dict) and isinstance(parsed.get("commits"), list):
                        row["commits"] = parsed["commits"]
                except json.JSONDecodeError:
                    pass
    if len(rows) >= 100:
        NOTICES.append(("other", Path(workdir).name, "open PR list capped at 100; some PRs may be missing"))
        _set_forge_incomplete(gitdir, "open PR list capped at 100")
    if ttl > 0:
        try:
            _atomic_write(ck, json.dumps({"viewer": viewer, "rows": rows}))
        except OSError:
            pass
    return decode_prs(rows, viewer=viewer, gitdir=gitdir)


MergedRef = Dict[str, object]     # number, url, merged_at, author, head_oid


def fetch_merged_refs(workdir: str, gitdir: str, ttl: int = PR_TTL) -> Dict[str, MergedRef]:
    """Branch names whose PR merged, with the commit that merged.

    `ahead == 0` cannot by itself tell "this landed" from "this never had a
    commit" — the tip is contained in the base either way. Only the forge knows,
    and asking costs one query with no statusCheckRollup, which is the field that
    makes the combined --state all query time out.

    The name alone is not evidence. Branch names are reused — `fix-typo`,
    `release`, a colleague's fork branch checked out to review — so a merged PR
    called X says nothing about the commits currently on your X. The head oid the
    forge merged is what the local HEAD is checked against, in `landed()`.
    """
    if not have("gh"):
        return {}
    origin = repo_facts(gitdir)[1]
    if not is_forge_origin(origin) or known_unseen(origin):
        return {}
    key = hashlib.sha1(("merged:" + (origin or workdir)).encode()).hexdigest()[:16]
    ck = cache_dir() / f"pr-{key}.json"
    if ttl > 0 and ck.exists() and (time.time() - ck.stat().st_mtime) < ttl:
        try:
            cached = json.loads(ck.read_text())
            # An older cache stored entries without the oids. Without them there
            # is no evidence to check, so it is a miss rather than a weaker hit.
            if all(isinstance(v, dict) and "merge_oid" in v for v in cached.values()):
                return cached
        except Exception:
            pass
    rc, out, _, _ = gh_json(["gh", "pr", "list", "--limit", "100", "--state", "merged",
                             "--json", "headRefName,headRefOid,mergeCommit,number,url,mergedAt,author,title"],
                            workdir, origin, timeout=30)
    if rc != 0 or not out:
        return {}
    try:
        # `gh pr list` returns newest first; keep the first entry per branch
        # name so an older reused branch does not overwrite the latest merge.
        refs: Dict[str, MergedRef] = {}
        for r in json.loads(out):
            name = r["headRefName"]
            if name not in refs:
                refs[name] = {
                    "number": int(r["number"]), "url": r.get("url", ""),
                    "title": r.get("title") or "",
                    "merged_at": r.get("mergedAt", ""),
                    "author": (r.get("author") or {}).get("login", ""),
                    "head_oid": r.get("headRefOid", ""),
                    "merge_oid": (r.get("mergeCommit") or {}).get("oid", ""),
                }
    except (json.JSONDecodeError, KeyError, ValueError):
        return {}
    if ttl > 0:
        try:
            _atomic_write(ck, json.dumps(refs))
        except OSError:
            pass
    return refs


def attach_closed_pr(w: Worktree, gitdir: str, workdir: str, ttl: int = PR_TTL) -> None:
    """Read only the closed history of this local branch, without check rollups.

    A reused branch name is not enough: only attach a closed PR whose head
    exactly matches this checkout. A closed PR never proves commits landed.
    """
    if w.pr or not w.branch or w.primary or w.is_base or not have("gh"):
        return
    # A branch whose commits are all strictly local has never been on the forge.
    if w.ahead > 0 and w.unpushed >= w.ahead and not w.landed:
        rc_up, up, _ = git(["config", "--get", f"branch.{w.branch}.remote"], cwd=w.path)
        if rc_up != 0 or not up:
            return
    origin = repo_facts(gitdir)[1]
    if not is_forge_origin(origin) or known_unseen(origin):
        return
    key = hashlib.sha1(("closed:" + origin + ":" + w.branch).encode()).hexdigest()[:16]
    ck = cache_dir() / f"pr-{key}.json"
    rows = None
    if ttl > 0 and ck.exists() and time.time() - ck.stat().st_mtime < ttl:
        try:
            data = json.loads(ck.read_text())
            if isinstance(data, list): rows = data
        except (OSError, ValueError): pass
    if rows is None:
        rc, out, err, _ = gh_json(["gh", "pr", "list", "--state", "closed", "--head", w.branch,
            "--limit", "100", "--json", "number,state,headRefOid,url,author,title"], workdir, origin, timeout=30)
        if rc != 0 or not out:
            NOTICES.append(("other", w.repo, "closed PR history unavailable; linked PR counts may be incomplete"))
            return
        try:
            rows = json.loads(out)
            if not isinstance(rows, list): raise ValueError("not a list")
        except ValueError:
            NOTICES.append(("other", w.repo, "unreadable closed PR history"))
            return
        if ttl > 0:
            try:
                _atomic_write(ck, json.dumps(rows))
            except OSError: pass
    if len(rows) >= 100:
        NOTICES.append(("other", w.repo, "closed branch history capped at 100; linked PR counts may be incomplete"))
    rc, head, _ = git(["rev-parse", "HEAD"], cwd=w.path)
    if rc != 0 or not head: return
    candidates = [r for r in rows if isinstance(r, dict) and r.get("state") == "CLOSED"
                  and r.get("headRefOid") == head and isinstance(r.get("number"), int)]
    if not candidates: return
    r = max(candidates, key=lambda r: r["number"])
    w.pr = PR(number=r["number"], state="CLOSED", draft=False, checks="none", review="none",
              url=r.get("url") or "", head_oid=head, title=r.get("title") or "",
              author=(r["author"].get("login", "") if isinstance(r.get("author"), dict) else ""))
    w.pr_activity = w.pr


def merged_activity(w: Worktree, ref: Optional[MergedRef], gitdir: str) -> Optional[PR]:
    """A PR can have merged while this checkout contains newer work.

    Keep that activity separate from the destructive-action classification.
    Ancestry connects this head to the merged tip; a reused name alone does not.
    """
    if not ref or not ref.get("head_oid"): return None
    rc, head, _ = git(["rev-parse", "HEAD"], cwd=w.path)
    if rc != 0 or not head: return None
    tip = str(ref["head_oid"])
    if head != tip and git(["merge-base", "--is-ancestor", tip, head], gitdir=gitdir)[0] != 0:
        return None
    return PR(number=int(ref["number"]), state="MERGED", draft=False, checks="none", review="none",
              url=str(ref.get("url", "")), merged_at=str(ref.get("merged_at", "")),
              author=str(ref.get("author", "")), head_oid=tip, title=str(ref.get("title") or ""))


def landed(gitdir: str, head: str, merged_oid: str, merge_oid: str = "") -> bool:
    """Whether every commit at `head` is inside the commit the forge merged.

    Equal oids is the common case. Otherwise `head` must be an ancestor of the
    merged tip — you have *fewer* commits than landed, which is still landed.
    The reverse (you committed after the merge) is not, and neither is an oid
    we do not have locally: `merge-base` fails on an unknown commit, and a
    failure here means "unproven", never "merged".

    One more proof needs no oid of the PR's at all: a squash merge whose
    change is byte-identical to this branch's. The PR's last head is often a
    commit this machine never saw — the branch was updated on the forge, then
    squashed and deleted — while the squash itself is on the base you
    fetched. Measured: a worktree whose six commits were all inside #695
    read "6 unpushed" for a month, because its head was not the PR's.
    """
    if not head or not merged_oid:
        return False
    if head == merged_oid:
        return True
    rc, _, _ = git(["merge-base", "--is-ancestor", head, merged_oid], gitdir=gitdir)
    if rc == 0:
        return True
    return bool(merge_oid) and squashed(gitdir, head, merge_oid)


def squashed(gitdir: str, head: str, merge_oid: str) -> bool:
    """Whether `merge_oid` made exactly the change this branch makes.

    Compared by patch-id, which ignores line numbers and whitespace in the
    hunk headers, so the squash still matches after the base moved under the
    branch. Anything short of identical — a commit added here after the
    merge, a fix-up made only on the forge — stays unproven.
    """
    rc, base, _ = git(["merge-base", f"{merge_oid}^", head], gitdir=gitdir)
    if rc != 0 or not base.strip():
        return False

    def patch_id(a: str, b: str) -> str:
        try:
            diff_proc = subprocess.run(
                ["git", "--git-dir", gitdir, "diff", a, b],
                capture_output=True, timeout=60, env={**os.environ, **GIT_ENV},
                text=True, errors="replace",
            )
            if diff_proc.returncode != 0 or not diff_proc.stdout.strip():
                return ""
            pid_proc = subprocess.run(
                ["git", "patch-id", "--stable"], input=diff_proc.stdout,
                capture_output=True, timeout=60, text=True, errors="replace",
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        out = pid_proc.stdout.split() if pid_proc.returncode == 0 else []
        return out[0] if out else ""

    mine = patch_id(base.strip(), head)
    return bool(mine) and mine == patch_id(f"{merge_oid}^", merge_oid)


SUBMITTED_REVIEW_STATES = {"APPROVED", "COMMENTED", "CHANGES_REQUESTED"}


def _viewer_review_fields(row: dict, viewer: str) -> Tuple[str, str, bool, str, bool]:
    """Compute (review_state, reviewed_at, rerequested, last_commit_at, review_done)
    for `viewer` on an open PR row. Missing data never claims `review_done`."""
    if not viewer:
        return "", "", False, "", False
    vlow = viewer.lower()
    author = ((row.get("author") or {}).get("login") or "").lower()
    # Latest submitted review by viewer across `reviews` and `latestReviews`.
    best_state, best_at, best_ts = "", "", 0
    for bucket in (row.get("reviews") or [], row.get("latestReviews") or []):
        for rv in bucket:
            if not isinstance(rv, dict):
                continue
            who = ((rv.get("author") or {}).get("login") or "").lower()
            state = str(rv.get("state") or "").upper()
            at = str(rv.get("submittedAt") or "")
            if who != vlow or state not in SUBMITTED_REVIEW_STATES or not at:
                continue
            ts = _parse_iso_unix(at)
            if ts >= best_ts:
                best_ts, best_at, best_state = ts, at, state
    # Re-requested explicitly as a user reviewer.
    rerequested = False
    for req in (row.get("reviewRequests") or []):
        if isinstance(req, dict) and str(req.get("login") or "").lower() == vlow:
            rerequested = True
            break
    # Latest commit timestamp on the PR.
    last_commit_at, last_commit_ts = "", 0
    for cm in (row.get("commits") or []):
        if not isinstance(cm, dict):
            continue
        at = str(cm.get("committedDate") or cm.get("authoredDate") or "")
        ts = _parse_iso_unix(at)
        if ts > last_commit_ts:
            last_commit_ts, last_commit_at = ts, at
    is_colleague = bool(author) and author != vlow
    # Require a verified review timestamp, not re-requested, and no commit pushed
    # after the review. If commits list was omitted (older/minimal fixture), do
    # not claim done unless `commits` key was explicitly present.
    has_commits_data = "commits" in row and isinstance(row.get("commits"), list)
    done = (is_colleague and bool(best_state) and best_ts > 0 and not rerequested
            and has_commits_data and (last_commit_ts == 0 or last_commit_ts <= best_ts))
    return best_state, best_at, rerequested, last_commit_at, done


def decode_prs(rows, viewer: str = "", gitdir: str = "") -> Tuple[Dict[str, PR], Counter, Counter, int]:
    """The PR map, from gh's rows or the cached copy of them."""
    prs: Dict[str, PR] = {}
    by_oid: Dict[str, PR] = {}
    bases: Counter = Counter()
    failure_rate: Counter = Counter()
    for r in rows:
        verdict, failing = rollup_verdict(r.get("statusCheckRollup"))
        name = r["headRefName"]
        rv_state, rv_at, rv_rereq, last_cm, rv_done = _viewer_review_fields(r, viewer)
        pr = PR(
            number=r["number"], state=r.get("state", "OPEN"),
            draft=bool(r.get("isDraft")), checks=verdict,
            review=r.get("reviewDecision") or "none", failing=failing,
            url=r.get("url", ""), title=r.get("title") or "",
            head_oid=r.get("headRefOid") or "",
            author=(r.get("author") or {}).get("login", ""),
            base=r.get("baseRefName") or "",
            viewer=viewer,
            viewer_review_state=rv_state,
            viewer_reviewed_at=rv_at,
            viewer_rerequested=rv_rereq,
            last_commit_at=last_cm,
            review_done=rv_done,
        )
        if name not in prs:
            prs[name] = pr
        if pr.head_oid and pr.head_oid not in by_oid:
            by_oid[pr.head_oid] = pr
        failure_rate.update(set(failing))
        if r.get("baseRefName"):
            bases[r["baseRefName"]] += 1
    if gitdir and by_oid:
        with _forge_lock:
            _open_prs_by_oid[gitdir] = by_oid
    return prs, bases, failure_rate, len(rows)


def match_open_pr(prs: Dict[str, PR], branch: Optional[str], upstream: str, head: str,
                  by_oid: Optional[Dict[str, PR]] = None) -> Optional[PR]:
    """Attach an open PR to a checkout, preferring commit identity over branch name.

    Order:
    1. Exact HEAD commit equal to a PR's `headRefOid` (works for detached HEAD
       review checkouts, renamed local branches, and avoids fork name collisions).
    2. Configured upstream branch name (e.g. `review/repo-12` tracking `origin/feat-x`).
    3. Local branch name (`prs.get(branch)`).
    """
    if head:
        if by_oid and head in by_oid:
            return by_oid[head]
        oid_hits = [p for p in prs.values() if p.head_oid and p.head_oid == head]
        if oid_hits:
            if upstream and upstream in prs and prs[upstream].head_oid == head:
                return prs[upstream]
            if branch and branch in prs and prs[branch].head_oid == head:
                return prs[branch]
            return oid_hits[0]
    if upstream and upstream in prs:
        return prs[upstream]
    if branch and branch in prs:
        return prs[branch]
    return None


def subtract_baseline(prs: Dict[str, PR], failure_rate: Counter, total: int) -> None:
    """Remove checks that fail across the whole repo from each PR's blame.

    A check failing on nearly every open PR is broken shared infrastructure; it
    says nothing about your branch. Measured on a real repo: one check failed on
    16 of 17 open PRs. Reporting that as "you are blocked" on each of them turns
    one infrastructure problem into N personal ones, and a tool that manufactures
    work is a tool you learn to ignore.

    We already hold every open PR, so the denominator is free.
    """
    if total < 3:
        for pr in prs.values():
            pr.distinct_failing = list(pr.failing)
        return
    endemic = {name for name, n in failure_rate.items() if n / total >= 0.5}
    for pr in prs.values():
        pr.distinct_failing = [f for f in pr.failing if f not in endemic]
        pr.endemic = [f for f in pr.failing if f in endemic]
        # The verdict has to move with the evidence. Leaving `checks` at
        # "failing" after deciding none of the failures are yours would let the
        # raw verdict veto the very correction we just made.
        if pr.failing and not pr.distinct_failing:
            pr.checks = "endemic"


# ─────────────────────────────────────────────────────────────────────────────
# Status derivation — the answer. Everything else is evidence.
#
# First match wins, and the ORDER is load-bearing. A broad rule placed early
# silently starves a narrow rule below it, and the symptom is a status that
# never appears in the output at all. Each ordering choice below is commented
# with what it would swallow if moved.
# ─────────────────────────────────────────────────────────────────────────────

TRUNK, MERGED, EMPTY = "trunk", "merged", "empty"
BLOCKED, REVIEW, WAITING, DRAFT = "blocked", "review", "waiting", "draft"
STALE, ACTIVE = "stale", "active"

ORDER = [BLOCKED, REVIEW, ACTIVE, WAITING, DRAFT, STALE, EMPTY, MERGED, TRUNK]

MEANING = {
    TRUNK:   "the base itself — not yours to finish",
    MERGED:  "landed; check local files before removal",
    EMPTY:   "nothing here the base does not already have",
    BLOCKED: "your move, and it is specific to this branch",
    REVIEW:  "changes requested — your move",
    WAITING: "someone else's move",
    DRAFT:   "yours, not yet offered",
    STALE:   "you forgot this exists",
    ACTIVE:  "your move",
}

GLYPH = {
    TRUNK: "=", MERGED: "*", EMPTY: "o", BLOCKED: "!", REVIEW: "!",
    WAITING: ">", DRAFT: ".", STALE: "~", ACTIVE: "+",
}

COLOR = {}


def init_colors() -> None:
    COLOR.update({
        TRUNK: C.blue, MERGED: C.dim + C.cyan, EMPTY: C.dim,
        BLOCKED: C.red, REVIEW: C.red, WAITING: C.yellow,
        DRAFT: C.dim + C.yellow, STALE: C.magenta, ACTIVE: C.green,
    })


def quiet_days(w: Worktree) -> int:
    """Days since anything happened here: the last commit, or the merge if later."""
    merged = w.pr.merged_at if w.pr else ""
    try:
        when = calendar.timegm(time.strptime(merged[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return w.age_days
    return min(w.age_days, int((time.time() - when) / 86400))


def worktree_times(path: str, gitdir: str) -> Tuple[int, int]:
    """(created, head_moved) for a linked worktree, as epoch seconds; 0 = unknown.

    Both come from the worktree's own directory under `.git/worktrees/`.
    `commondir` is written once, when `git worktree add` makes the folder, so
    its mtime is the creation time on every filesystem, with no need for a
    birth time. HEAD's reflog gains a line on every commit, checkout, pull,
    rebase or reset, so its mtime is the last time anyone did git work here.
    The index is deliberately not consulted: any editor's background
    `git status` rewrites it, which would make every open project "active".
    """
    admin = _worktree_gitdir(path, gitdir)
    if not admin or os.path.realpath(admin) == os.path.realpath(gitdir):
        return 0, 0
    def mtime(*parts: str) -> int:
        try:
            return int(os.stat(os.path.join(admin, *parts)).st_mtime)
        except OSError:
            return 0
    return mtime("commondir"), max(mtime("logs", "HEAD"), mtime("HEAD"))


def idle_days(w: Worktree) -> Tuple[int, str]:
    """Days since anything happened to this folder, and what that was.

    `quiet_days` knows commits and merges. A folder is also not idle if it
    was made recently or its HEAD moved recently. Measured: a worktree
    created seconds earlier on a base last committed to seven weeks before
    read "safe to delete, nothing of its own", and a sweep would have taken
    it from under the session that had just opened it.
    """
    best, what = quiet_days(w), "worked on"
    now = time.time()
    for when, label in ((w.head_moved, "worked on"), (w.created, "created")):
        if when > 0:
            d = max(0, int((now - when) / 86400))
            if d < best or (d == best and label == "created" and w.ahead == 0):
                best, what = d, label
    return best, what


_process_dirs: Optional[set] = None
_process_dirs_lock = threading.Lock()


def process_dirs() -> set:
    """The working directory of every process this user is running.

    One `lsof` per run, shared by every probe. A shell, an editor's language
    server or a coding agent sitting in a worktree is the plainest evidence
    that it is in use, and no amount of reading git can see it. Absent or
    slow `lsof` yields nothing, which only means this signal is not there.
    """
    global _process_dirs
    with _process_dirs_lock:
        if _process_dirs is None:
            _, out, _ = sh(["lsof", "-a", "-d", "cwd", "-Fn"], timeout=8)
            _process_dirs = {os.path.realpath(l[1:]) for l in out.splitlines()
                             if l.startswith("n/") and len(l) > 2}
        return _process_dirs


def path_in_use(path: str) -> bool:
    root = os.path.realpath(path)
    return any(d == root or d.startswith(root + os.sep) for d in process_dirs())


def folder_origin(path: str) -> str:
    """Whose convention put the folder here. A label, never a safety input."""
    parts = os.path.realpath(path).split(os.sep)
    for i in range(len(parts) - 1):
        if parts[i] == ".claude" and parts[i + 1] == "worktrees":
            return "claude"
    return "codex" if ".codex" in parts else ""


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


def lock_info(w: Worktree) -> Optional[dict]:
    """What a `git worktree lock` on this folder most likely means.

    Coding agents lock a worktree for as long as a session runs in it, so
    "unlock it in Terminal first" is advice to pull a folder from under a
    live agent. A lock is read as an agent's when its reason says so or the
    folder sits where an agent puts its worktrees. `stale` is claimed only
    when the reason names a process id and that process is gone; without
    one, nobody here can tell, and it is left alone.
    """
    if not w.locked:
        return None
    low = w.locked.lower()
    agent = bool(w.origin) or any(k in low for k in ("claude", "codex", "agent", "session"))
    m = re.search(r"\bpid\D{0,3}(\d+)", low)
    pid = int(m.group(1)) if m else None
    return {"reason": w.locked, "agent": agent, "pid": pid,
            "stale": bool(pid) and not pid_alive(pid)}


def lock_reason(w: Worktree) -> str:
    info = lock_info(w) or {}
    if info.get("stale"):
        return (f"locked by a session that has ended ({w.locked}) — "
                f"`git worktree unlock` releases it")
    if info.get("agent"):
        return f"an agent session is running here ({w.locked}) — it unlocks when the session ends"
    return f"worktree is locked: {w.locked} — unlock it in Terminal first"


def derive_status(w: Worktree, stale_days: int) -> str:
    pr = w.pr
    # Every "finished" verdict is a claim about a base. With no base resolved,
    # ahead/behind are both 0 by default, which makes an untouched branch look
    # identical to a fully merged one. Refusing to decide is the only honest
    # answer, and it keeps `reap` away from work it cannot reason about.
    grounded = w.base_source != "unresolved" and w.base != "(none)"

    # B1. The base branch is trivially an ancestor of itself, so every naive
    #     "merged" test reports the integration branch as reapable. It is the
    #     one branch that is never finished and must never be reaped.
    if w.is_base and grounded:
        return TRUNK

    # Uncommitted work outranks everything below: whatever the remote thinks,
    # there is state here that exists nowhere else. Except where there is not:
    # a merged PR whose only leftovers are deleted tracked files has nothing
    # here that git lacks. Measured: 724 files gone from a squash-merged
    # checkout kept it out of `merged` for a month.
    landed_clean = pr is not None and pr.state == "MERGED" and w.would_lose == 0
    if not w.clean and not landed_clean:
        # ...but a dirty tree nothing has happened to for weeks is forgotten,
        # not in flight. Only an open PR keeps it in flight: a merged one is
        # work that landed with a file left behind. That case used to read
        # "your move" — three worktrees here, merged 20 to 43 days ago, each
        # holding one stray file — because this guard asked only for no PR.
        if (pr is None or pr.state != "OPEN") and quiet_days(w) > stale_days:
            return STALE
        return ACTIVE

    if pr and pr.state == "OPEN":
        # B3. Only failures distinct from the repo-wide baseline are yours.
        if pr.review == "CHANGES_REQUESTED":
            return REVIEW
        if pr.distinct_failing:
            return BLOCKED
        if pr.draft:
            return DRAFT
        # B4. `waiting` must not require checks == passing. A repo with no CI
        #     reports "none" forever, so requiring green makes `waiting`
        #     unreachable there and mislabels "awaiting review" as "your move".
        if pr.checks in ("passing", "none", "pending", "endemic"):
            return WAITING
        return ACTIVE

    if pr and pr.state == "MERGED":
        return MERGED

    if not grounded:
        return STALE if w.age_days > stale_days else ACTIVE

    # B2. `ahead == 0` means the tip is already contained in the base — but that
    #     is true both for work that landed AND for a branch that never had a
    #     commit. They are different answers: one is finished, the other was
    #     abandoned before it began. Only a merged PR proves the first, and that
    #     case was handled above; with no such proof this is `empty`. A branch
    #     created a minute ago with no commits used to read "landed; safe to
    #     reap" here, which is the one label a zero-commit branch must never get.
    if w.ahead == 0:
        return EMPTY

    # B5. `stale` must be tested before the catch-all. "Ahead of base with no
    #     PR" describes forgotten work precisely, so an `active` rule containing
    #     that clause swallows the entire population `stale` exists to name.
    if w.age_days > stale_days:
        return STALE
    return ACTIVE


# ─────────────────────────────────────────────────────────────────────────────
# Disk
# ─────────────────────────────────────────────────────────────────────────────

_SIZE_CACHE: Dict[str, List] = {}
_SIZE_CACHE_TTL = 900          # 15 min: long enough to be free, short enough to be true
_size_cache_loaded = False
# Measuring runs on a thread pool, and every worker calls load_size_cache().
# The flag alone let a second worker past while the first was still pruning,
# and its writes broke that loop ("dictionary changed size during iteration"),
# failing the whole measure.
_size_cache_lock = threading.Lock()


def _size_cache_file() -> Path:
    return cache_dir() / "sizes.json"


def load_size_cache() -> None:
    global _size_cache_loaded
    if _size_cache_loaded:
        return
    with _size_cache_lock:
        if _size_cache_loaded:
            return
        try:
            loaded = json.loads(_size_cache_file().read_text())
        except Exception:
            loaded = {}
        # Paths that no longer exist, and entries past their TTL: pruned on
        # load, not only on write, so a run that measures nothing still tidies.
        # Pruned before it is shared, so no other worker can see it half done.
        now = time.time()
        _SIZE_CACHE.update({k: v for k, v in loaded.items()
                            if now - v[1] < _SIZE_CACHE_TTL and os.path.exists(k)})
        _size_cache_loaded = True


def save_size_cache() -> None:
    with _size_cache_lock:
        if not _SIZE_CACHE:
            return
        now = time.time()
        fresh = {k: v for k, v in _SIZE_CACHE.items() if now - v[1] < _SIZE_CACHE_TTL}
    try:
        _atomic_write(_size_cache_file(), json.dumps(fresh))
    except OSError:
        pass


def forget_size(path: str) -> None:
    """Drop cached sizes for a path and everything under it, after we change it."""
    with _size_cache_lock:
        for k in [k for k in _SIZE_CACHE if k == path or k.startswith(path + os.sep)]:
            _SIZE_CACHE.pop(k, None)


def du_many(paths: List[str], timeout: int = 600) -> Dict[str, int]:
    """Size several paths in one `du`.

    One spawn per path is the whole cost of a sized scan: a monorepo worktree
    has about thirty reclaimable directories, and nineteen of those worktrees
    meant nearly six hundred processes to answer one question. `du -sk a b c`
    answers it once, and its output is already keyed by path.
    """
    if not paths:
        return {}
    load_size_cache()
    now = time.time()
    out: Dict[str, int] = {}
    ask: List[str] = []
    with _size_cache_lock:
        for p in paths:
            hit = _SIZE_CACHE.get(p)
            if hit and (now - hit[1]) < _SIZE_CACHE_TTL:
                out[p] = int(hit[0])
            else:
                ask.append(p)
    if not ask:
        return out
    rc, text, _ = sh(["du", "-sk"] + ask, timeout=timeout)
    # du keeps going after an unreadable path, so a non-zero exit still carries
    # usable lines for everything it did manage to read.
    fresh: Dict[str, List] = {}
    for line in text.splitlines():
        parts = line.split("\t", 1)
        if len(parts) != 2:
            continue
        try:
            kb = int(parts[0].strip())
        except ValueError:
            continue
        path = parts[1]
        out[path] = kb
        fresh[path] = [kb, now]
    if fresh:
        with _size_cache_lock:
            _SIZE_CACHE.update(fresh)
    for p in ask:
        out.setdefault(p, -1)
    return out


def du_kb(path: str, timeout: int = 120, cache: bool = True) -> int:
    if cache:
        load_size_cache()
        with _size_cache_lock:
            hit = _SIZE_CACHE.get(path)
        if hit and (time.time() - hit[1]) < _SIZE_CACHE_TTL:
            return int(hit[0])
    rc, out, _ = sh(["du", "-sk", path], timeout=timeout)
    if rc != 0 or not out:
        return -1
    try:
        kb = int(out.split()[0])
    except (ValueError, IndexError):
        return -1
    if cache:
        with _size_cache_lock:
            _SIZE_CACHE[path] = [kb, time.time()]
    return kb


# Ignored entries the probe's own status call already reported, per worktree.
# A sized scan used to walk every tree twice: once for dirty state, once for
# the ignored list, and both are answered by one `git status`.
_IGNORED: Dict[str, List[str]] = {}


def local_inventory_problem(rc: int, error: str) -> str:
    if rc == 0 and not error.strip():
        return ""
    detail = error.strip().splitlines()[0] if error.strip() else f"Git exited {rc}"
    return "cannot verify local files: " + detail[:160]


def ignored_entries(path: str) -> List[str]:
    """Top-level ignored paths, as git itself reports them.

    `--ignored=traditional` collapses a wholly-ignored directory to one entry,
    so a 40,000-file node_modules costs one line instead of forty thousand.
    This is what keeps the scan agnostic: the repo's own .gitignore decides what
    is ignored, and we only decide what is *safe*.

    Served from the probe's status call when it asked for them; otherwise one
    call here.
    """
    if path in _IGNORED:
        return _IGNORED[path]
    # --untracked-files=no suppresses the ignored list too, so it cannot be used
    # here however much faster it looks.
    rc, out, err = git(
        ["status", "--porcelain=v2", "--ignored=traditional"], cwd=path, timeout=90,
    )
    # Git may return success while warning that a directory was skipped. A
    # partial inventory is not evidence that protected local files are absent.
    problem = local_inventory_problem(rc, err)
    if problem:
        raise OSError(problem)
    # Not memoised here: only the probe's capture is trusted to be current,
    # and a listing kept across two measurements of one tree would miss what
    # a build wrote in between.
    return parse_ignored(out)


def parse_ignored(porcelain_v2: str) -> List[str]:
    entries = []
    for ln in porcelain_v2.splitlines():
        if ln.startswith("! "):
            path = unquote_path(ln[2:])
            if path is not None:
                entries.append(path)
    return entries


def unquote_path(raw: str) -> Optional[str]:
    """A path as git prints it, back to the path on disk.

    Git C-quotes a path holding a space, a quote, a control character or any
    non-ASCII byte: `"cach\303\251dir/"` is `cachédir/`. The escapes are of
    UTF-8 *bytes*, so decoding them as characters yields `cachÃ©dir/` - a path
    that does not exist, which then silently dropped out of both the size and
    the plan. Decode the escapes to bytes, then the bytes as UTF-8. None means
    it could not be decoded, and a path we cannot name is a path we do not touch.
    """
    raw = raw.strip()
    if not (raw.startswith('"') and raw.endswith('"') and len(raw) >= 2):
        return raw
    try:
        return raw[1:-1].encode("utf-8").decode("unicode_escape") \
                  .encode("latin-1").decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError, ValueError):
        return None


def measure(w: Worktree, want_detail: bool = True) -> None:
    """Fill in size_kb / reclaim_kb and the three path buckets."""
    if not want_detail:
        w.size_kb = du_kb(w.path)
        return
    safe: List[Tuple[str, str]] = []
    try:
        entries = ignored_entries(w.path)
    except OSError as e:
        w.uncertain = w.uncertain or str(e)
        return
    for entry in entries:
        if record_ignored(w, entry) == SAFE:
            safe.append((entry, os.path.join(w.path, entry)))
    w.ignored_scanned = True
    unknown = [os.path.join(w.path, e.rstrip("/")) for e in w.unknown_paths]
    sizes = du_many([w.path] + [full for _, full in safe] + unknown)
    w.unknown_kb = (sum(sizes.get(p, -1) for p in unknown)
                    if all(sizes.get(p, -1) >= 0 for p in unknown) else -1)
    w.size_kb = sizes.get(w.path, -1)
    reclaim = 0
    for entry, full in safe:
        kb = sizes.get(full, -1)
        if kb > 0:
            reclaim += kb
            w.reclaim_paths.append(entry)
    # A du that timed out is not a checkout with nothing to clean: tens of
    # gigabytes of Cargo output once read as 0 here. Unmeasured says so.
    if safe and all(sizes.get(full, -1) < 0 for _, full in safe):
        reclaim = -1
    w.reclaim_kb = reclaim


def human(kb: int) -> str:
    """A size, with the unit spelled far enough to be a unit.

    `348M` was `348` with a letter after it, and the letter is the only thing
    saying this column is bytes at all. In a row of plain counts — 3 needing
    you, 17 forgotten, 56 commits only here — it reads as "348 million", which
    is a perfectly sensible thing for a column of counts to say and is wrong.
    `MB` cannot be read as anything but a size, and costs one character.
    """
    if kb < 0:
        return "—"
    units = [("TB", 1 << 30), ("GB", 1 << 20), ("MB", 1 << 10)]
    for suffix, factor in units:
        # At a thousand of the smaller unit, not 1024: "1015MB" beside
        # "2.8GB" read as a bigger number than a gigabyte. It is 1.0GB.
        if kb >= factor * 1000 // 1024:
            v = kb / factor
            return f"{v:.1f}{suffix}" if v < 10 else f"{v:.0f}{suffix}"
    return f"{kb}KB"


# ─────────────────────────────────────────────────────────────────────────────
# Gather
# ─────────────────────────────────────────────────────────────────────────────

_state: Dict[str, dict] = {}
_state_loaded = False
_state_ignore_file = False  # --refresh: start empty, and overwrite on save
_state_lock = threading.Lock()


def _state_file() -> Path:
    return cache_dir() / "state.json"


def load_state() -> None:
    global _state_loaded
    if _state_loaded:
        return
    with _state_lock:
        if _state_loaded:
            return
        if not _state_ignore_file:
            try:
                loaded = json.loads(_state_file().read_text())
                if isinstance(loaded, dict):
                    _state.update(loaded)
            except Exception:
                pass
        _state_loaded = True


def save_state() -> None:
    with _state_lock:
        if not _state:
            return
        snapshot = dict(_state)
    try:
        _atomic_write(_state_file(), json.dumps(snapshot))
    except OSError:
        pass


def _worktree_gitdir(path: str, gitdir: str) -> Optional[str]:
    """The directory holding this worktree's HEAD and index, or None.

    A linked worktree's .git is a file naming it, absolute or - with
    worktree.useRelativePaths - relative to the worktree. The main checkout's
    .git is the common dir itself. None means we cannot find it, and a
    fingerprint that cannot see HEAD must not exist rather than exist weakly.
    """
    dot = os.path.join(path, ".git")
    if os.path.isdir(dot):
        return dot
    try:
        with open(dot) as fh:
            target = fh.read().strip().split("gitdir:", 1)[-1].strip()
    except OSError:
        return None
    if not target:
        return None
    if not os.path.isabs(target):
        target = os.path.normpath(os.path.join(path, target))
    return target if os.path.isdir(target) else None


_packed_cache: Dict[str, Tuple[str, Dict[str, str]]] = {}


def _packed_refs(gitdir: str) -> Tuple[str, Dict[str, str]]:
    """(stat signature, {refname: oid}) for packed-refs, parsed once per change."""
    p = os.path.join(gitdir, "packed-refs")
    try:
        st = os.stat(p)
    except OSError:
        return "-", {}
    sig = f"{st.st_mtime_ns}:{st.st_size}"
    hit = _packed_cache.get(gitdir)
    if hit and hit[0] == sig:
        return sig, hit[1]
    refs: Dict[str, str] = {}
    try:
        with open(p) as fh:
            for line in fh:
                if line[:1] in ("#", "^"):
                    continue
                parts = line.split()
                if len(parts) == 2:
                    refs[parts[1]] = parts[0]
    except OSError:
        return sig, {}
    _packed_cache[gitdir] = (sig, refs)
    return sig, refs


def ref_value(gitdir: str, refname: str) -> Optional[str]:
    """What a ref points at, read from disk: the loose file first, then
    packed-refs. Loose wins, as it does in git. None when the ref does not exist."""
    try:
        with open(os.path.join(gitdir, refname)) as fh:
            v = fh.read().strip()
        if v:
            return v
    except OSError:
        pass
    return _packed_refs(gitdir)[1].get(refname)


def _refs_digest(gitdir: str) -> Optional[str]:
    """One hash over every loose ref file's path, mtime and size.

    A directory's mtime moves only when its *direct* entries change, so
    stat'ing refs/heads saw a commit on `main` and was blind to one on
    `feat/sprint/x`, and stat'ing refs/remotes never saw a fetch move
    origin/main. Whether the cache was correct depended on the team's branch
    naming convention. Walking the files is the only stat-based answer that
    does not; a repo has hundreds of loose refs at most, and a scandir over
    them costs less than one git process.
    """
    h = hashlib.sha1()
    stack = [os.path.join(gitdir, "refs")]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
            for e in entries:
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                else:
                    st = e.stat(follow_symlinks=False)
                    h.update(f"{e.path}:{st.st_mtime_ns}:{st.st_size}\n".encode())
        except OSError:
            return None
    return h.hexdigest()[:20]


def fingerprint(path: str, gitdir: str, salt: Sequence[str] = ()) -> str:
    """A signature of everything the cached history answers depend on.

    Pure file IO - no subprocess - which is the point: a fingerprint that
    costs a git invocation to compute saves nothing.

    What it reads, and why each is a value rather than a directory stat:

    * HEAD's content and, for a symbolic HEAD, the oid of the branch it names,
      from the loose file or packed-refs. The branch ref is *read*, not
      stat'ed, because an oid is always 40 bytes and a rewrite within one
      mtime tick would otherwise look identical.
    * The index's own checksum - git stores a hash of the index's content in
      its last twenty bytes - since staging changes what the history calls
      compare. Content, not mtime, so a coarse or skewed clock cannot hide a
      rewrite.
    * A digest over every loose ref file under refs/ (heads, remotes, tags),
      and packed-refs' stat, so a fetch, a push, a pack, a prune or a commit
      on any branch invalidates regardless of how deeply the ref is nested.
    * The repo config, for the branch's upstream; the tool config, for a
      pinned base; and `salt` - facts held in memory rather than on disk, such
      as the base ref's own oid and the oid the forge says merged.

    Anything it cannot read makes it empty, and an empty fingerprint is never
    cached against. A placeholder in one slot would keep the key well-formed
    while quietly removing the thing it was meant to watch.

    Repos on the reftable backend keep refs in a binary table this does not
    parse, so they are never cached: correct and slower beats fast and stale.
    """
    wt_git = _worktree_gitdir(path, gitdir)
    if wt_git is None or os.path.exists(os.path.join(gitdir, "reftable")):
        return ""
    parts: List[str] = []
    for p in (os.path.join(wt_git, "HEAD"), os.path.join(gitdir, "config")):
        try:
            st = os.stat(p)
        except OSError:
            return ""
        parts.append(f"{st.st_mtime_ns}:{st.st_size}")
    try:
        with open(os.path.join(wt_git, "index"), "rb") as fh:
            fh.seek(-20, os.SEEK_END)
            parts.append(fh.read(20).hex())
    except (OSError, ValueError):
        return ""
    try:
        with open(os.path.join(wt_git, "HEAD")) as fh:
            head = fh.read().strip()
    except OSError:
        return ""
    if not head:
        return ""
    parts.append(head)
    if head.startswith("ref: "):
        parts.append(ref_value(gitdir, head[5:].strip()) or "-")   # "-": unborn branch
    parts.append(_packed_refs(gitdir)[0])
    digest = _refs_digest(gitdir)
    if digest is None:
        return ""
    parts.append(digest)
    try:
        parts.append(str(config_path().stat().st_mtime_ns))
    except OSError:
        parts.append("-")
    parts.extend(salt)
    return "|".join(parts)


_identity: Dict[str, str] = {}
_identity_lock = threading.Lock()


def identity(gitdir: str, path: str) -> str:
    """Your commit email(s) in this checkout, lowercased and comma-joined.

    Keyed by checkout path so per-directory `includeIf` git rules apply to
    linked worktrees too, and uses `--get-all` so secondary configured emails
    are recognised as yours rather than a colleague's.
    """
    key = os.path.realpath(path)
    with _identity_lock:
        hit = _identity.get(key)
    if hit is not None:
        return hit
    _, out, _ = git(["config", "--get-all", "user.email"], cwd=path)
    emails = sorted({e.strip().lower() for e in out.splitlines() if e.strip()})
    value = ",".join(emails)
    with _identity_lock:
        _identity[key] = value
    return value


def base_value(gitdir: str, base: Optional[str]) -> str:
    """The oid the resolved base points at, so a moved base is content-compared."""
    if not base or base == "(none)":
        return "-"
    ref = base if base.startswith("refs/") else "refs/remotes/" + base
    return ref_value(gitdir, ref) or ref_value(gitdir, "refs/heads/" + base) or "-"


STATE_VERSION = 8       # bumped whenever what a fingerprint covers, or how a base is chosen, changes


CACHED_FIELDS = ("ahead", "behind", "last_commit", "unpushed", "unpushed_mine",
                 "my_commits", "base", "base_source",
                 "landed", "solo_log")


def _head_oid_fast(path: str, gitdir: str) -> str:
    """Resolve HEAD's 40-char commit OID via direct file read when possible."""
    wt_git = _worktree_gitdir(path, gitdir)
    if wt_git:
        try:
            raw = Path(wt_git, "HEAD").read_text().strip()
            if raw.startswith("ref: "):
                val = ref_value(gitdir, raw[5:].strip())
                if val:
                    return val
            elif len(raw) >= 40:
                return raw
        except OSError:
            pass
    rc, out, _ = git(["rev-parse", "HEAD"], cwd=path)
    return out.strip() if rc == 0 else ""


def _upstream_branch(gitdir: str, branch: Optional[str]) -> str:
    """Short remote branch name configured as `branch.<branch>.merge`, or ''."""
    if not branch:
        return ""
    rc, merge, _ = git(["config", "--get", f"branch.{branch}.merge"], gitdir=gitdir)
    if rc != 0 or not merge:
        return ""
    return merge.replace("refs/heads/", "", 1).strip()


def probe_worktree(gitdir: str, repo: str, main_wt: str, path: str,
                   branch: Optional[str], cfg: dict, pr_bases: Counter,
                   prs: Dict[str, PR],
                   merged_refs: Optional[Dict[str, MergedRef]] = None,
                   want_ignored: bool = False) -> Optional[Worktree]:
    """Everything knowable about one worktree. Pure reads; safe to run in parallel.

    `want_ignored` folds the ignored listing a sized scan needs into the status
    call that runs anyway, instead of a second full-tree walk later."""
    if not os.path.isdir(path):
        return None
    load_state()
    w = Worktree(
        repo=repo, path=path, branch=branch,
        primary=(os.path.realpath(path) == os.path.realpath(main_wt)),
        base="(none)", base_source="unresolved", repo_id=os.path.realpath(gitdir),
    )

    # The working tree first, and before the fingerprint. `git status` may
    # rewrite the index to settle racy timestamps, and a fingerprint taken
    # before it would be stale by the end of this same run - the run would act
    # on values it was about to invalidate, then miss twice more.
    status_args = ["status", "--porcelain=v2", "--untracked-files=normal"]
    if want_ignored:
        status_args.append("--ignored=traditional")
    rc, pv2, status_error = git(status_args, cwd=path, timeout=90)
    _IGNORED.pop(path, None)
    problem = local_inventory_problem(rc, status_error)
    if problem:
        w.uncertain = problem
    elif want_ignored:
        _IGNORED[path] = parse_ignored(pv2)
    for line in pv2.splitlines():
        if line.startswith(("1 ", "2 ")):
            xy = line.split()[1]
            if xy[0] != ".":
                w.staged += 1
            if xy[1] != ".":
                w.unstaged += 1
            w.deleted += xy.count("D")
        elif line.startswith("u "):
            # Unmerged conflict entry: always uncommitted work, never clean.
            w.unstaged += 1
        elif line.startswith("? "):
            w.untracked += 1

    merged = (merged_refs or {}).get(branch) if branch else None
    merged_oid = str(merged["head_oid"]) if merged else "-"
    merge_oid = str(merged.get("merge_oid", "")) if merged else ""
    top_vote = pr_bases.most_common(1)[0][0] if pr_bases else ""
    with _forge_lock:
        by_oid = dict(_open_prs_by_oid.get(gitdir) or {})
    head_for_pr = _head_oid_fast(path, gitdir) if (prs or by_oid) else ""
    upstream = _upstream_branch(gitdir, branch) if (branch and prs) else ""
    open_pr = match_open_pr(prs, branch, upstream, head_for_pr, by_oid=by_oid) if (prs or by_oid) else None
    pr_base = open_pr.base if open_pr else ""
    colleague_pr = bool(open_pr and open_pr.state == "OPEN" and open_pr.viewer
                        and open_pr.author and open_pr.author.lower() != open_pr.viewer.lower())
    check_my_commits = colleague_pr or is_named_review(w)
    me = identity(gitdir, path)
    with _state_lock:
        cached = _state.get(path)
    if cached is not None and cached.get("v") != STATE_VERSION:
        cached = None

    def fp_for(base: Optional[str]) -> str:
        return fingerprint(path, gitdir,
                           salt=(merged_oid, merge_oid, top_vote, pr_base, me,
                                 "1" if check_my_commits else "0",
                                 base_value(gitdir, base)))

    fp = fp_for(cached["base"]) if cached else ""
    fresh = (bool(fp) and cached is not None and cached.get("fp") == fp
             and all(f in cached for f in CACHED_FIELDS))

    if fresh:
        # Nothing HEAD, the index or the refs depend on has moved, so the
        # history answers cannot have changed. Six git invocations per worktree,
        # skipped - which across sixty of them is most of a refresh.
        for field in CACHED_FIELDS:
            setattr(w, field, cached[field])
    else:
        base, source = resolve_base(gitdir, repo, branch, cfg, pr_bases, pr_base)
        w.base, w.base_source = base or "(none)", source
        head_rc, head, _ = git(["rev-parse", "HEAD"], cwd=path)
        if head_rc != 0 or not head:
            head = ""
            w.uncertain = w.uncertain or "cannot read HEAD commit"
        w.landed = bool(merged) and landed(gitdir, head, merged_oid, merge_oid)
        if base and head and ref_exists(gitdir, base):
            rc, ab, _ = git(["rev-list", "--left-right", "--count", f"{base}...{head}"],
                            gitdir=gitdir)
            parts = ab.split() if rc == 0 and ab else []
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                w.behind, w.ahead = int(parts[0]), int(parts[1])
            else:
                w.uncertain = w.uncertain or "cannot compare branch with its base"
        ts = git(["log", "-1", "--format=%ct"], cwd=path)[1]
        w.last_commit = int(ts) if ts.isdigit() else 0
        # Commits reachable from HEAD that no remote-tracking ref contains -
        # i.e. work that exists on this machine and nowhere else. Asking the
        # branch's upstream instead answers nothing when there is no upstream,
        # and "no upstream" is exactly the case where everything is unpushed.
        # Getting this backwards lets `reap` delete the only copy of someone's
        # work.
        _, solo, _ = git(["rev-list", "--count", "HEAD", "--not", "--remotes"], cwd=path)
        w.unpushed = int(solo) if solo.isdigit() else max(w.ahead, 1)
        if w.unpushed > 0:
            # The same revision walk, asked who wrote each commit and what it
            # says. The subjects are capped at five: this is a reminder of
            # what is at stake, not a log viewer, and it rides inside an
            # envelope the app re-reads every five minutes.
            _, log, _ = git(["log", "--format=%ae%x00%s", "HEAD",
                             "--not", "--remotes"], cwd=path, timeout=60)
            rows = [l.split("\0", 1) for l in log.splitlines() if "\0" in l]
            # With no identity configured there is no telling whose they are,
            # so all of them count: overstating a risk is the safe mistake.
            my_emails = {e for e in me.split(",") if e}
            mine = [r for r in rows if not my_emails or r[0].strip().lower() in my_emails]
            w.unpushed_mine = len(mine) if rows else w.unpushed
            w.solo_log = [r[1].strip()[:120] for r in (mine or rows)[:5] if r[1].strip()]
        if w.landed:
            # Proven inside what the forge merged, so not at risk whoever
            # wrote them. `unpushed` keeps the raw count, as evidence.
            w.unpushed_mine = 0
        if check_my_commits and base and head and w.ahead > 0 and ref_exists(gitdir, base):
            # Confirm the viewer did not author any commits on a colleague's PR
            # or a named review branch.
            rc_au, authors, _ = git(["log", "--format=%ae", f"{base}..{head}"],
                                    gitdir=gitdir, timeout=60)
            my_emails = {e for e in me.split(",") if e}
            if rc_au != 0 or not my_emails:
                w.my_commits = w.ahead
            else:
                w.my_commits = sum(1 for a in authors.splitlines()
                                   if a.strip().lower() in my_emails)
        fp = fp_for(w.base)
        if fp and not w.uncertain:
            with _state_lock:
                _state[path] = dict({f: getattr(w, f) for f in CACHED_FIELDS},
                                    fp=fp, v=STATE_VERSION)

    def _base_branch_name(ref: str) -> str:
        if ref.startswith("refs/heads/"):
            return ref[len("refs/heads/"):]
        if ref.startswith("refs/remotes/"):
            rest = ref[len("refs/remotes/"):]
            return rest.split("/", 1)[1] if "/" in rest else rest
        if "/" in ref:
            head_part, tail = ref.split("/", 1)
            # Only strip a remote prefix when the ref is actually a remote-tracking ref,
            # not a local branch with a slash such as `release/1.0`.
            if ref_exists(gitdir, f"refs/remotes/{ref}") and not ref_exists(gitdir, f"refs/heads/{ref}"):
                return tail
            if head_part == base_remote(gitdir):
                return tail
        return ref

    w.is_base = bool(branch) and w.base != "(none)" and _base_branch_name(w.base) == branch
    w.age_days = int((time.time() - w.last_commit) / 86400) if w.last_commit else 9999

    w.pr = open_pr
    if branch and w.pr is None and merged and w.landed:
        # A merged PR by this name is attached only once the commits here are
        # proven to be inside what merged. Otherwise the branch is judged on
        # its git state alone, like any branch with no PR.
        w.pr = PR(number=int(merged["number"]), state="MERGED", draft=False,
                  checks="none", review="none", url=str(merged["url"]),
                  merged_at=str(merged["merged_at"]), author=str(merged["author"]),
                  head_oid=merged_oid, title=str(merged.get("title") or ""))

    if os.path.isfile(os.path.join(path, ".gitmodules")):
        rc, modules, _ = git(["ls-files", "--stage"], cwd=path)
        w.has_submodules = rc == 0 and any(l.startswith("160000 ") for l in modules.splitlines())

    w.pr_activity = w.pr or merged_activity(w, merged, gitdir)
    w.status = derive_status(w, int(cfg.get("stale_days", 14)))
    if not w.primary:
        w.created, w.head_moved = worktree_times(path, gitdir)
        w.in_use = path_in_use(path)
        w.origin = folder_origin(path)
    return w


def scan_repo(gitdir: str, cfg: dict, want_ignored: bool = False) -> List[Worktree]:
    repo = Path(gitdir).parent.name
    rc, out, _ = git(["worktree", "list", "--porcelain"], gitdir=gitdir)
    if rc != 0:
        return []
    entries = parse_worktree_list(out)
    if not entries:
        return []
    main_wt = str(Path(gitdir).parent)

    pr_bases: Counter = Counter()
    prs: Dict[str, PR] = {}
    merged_refs: Dict[str, MergedRef] = {}
    if have("gh"):
        probe = next((p for p, _ in entries if os.path.isdir(p)), None)
        if probe:
            prs, pr_bases, failure_rate, total = fetch_prs(probe, gitdir)
            subtract_baseline(prs, failure_rate, total)
            merged_refs = fetch_merged_refs(probe, gitdir)

    # Each worktree costs ~5 git invocations and they do not touch each other.
    # Bound inner width so nested repo+worktree pools do not storm posix_spawn.
    workers = max(1, min(6, len(entries)))
    with futures.ThreadPoolExecutor(max_workers=workers) as pool:
        results = pool.map(
            lambda e: probe_worktree(gitdir, repo, main_wt, e[0], e[1], cfg,
                                     pr_bases, prs, merged_refs, want_ignored),
            entries)
    rows = [w for w in results if w is not None]
    with _forge_lock:
        pr_unknown = _forge_incomplete.get(gitdir, "")
    if pr_unknown:
        for w in rows:
            w.pr_unknown = pr_unknown
    if have("gh"):
        with futures.ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda w: attach_closed_pr(w, gitdir, w.path), rows))
    locks = {}
    for block in out.strip().split("\n\n"):
        lines = block.splitlines()
        path = next((l[9:] for l in lines if l.startswith("worktree ")), "")
        reason = next((l[6:].strip() or "locked" for l in lines if l == "locked" or l.startswith("locked ")), "")
        if path and reason:
            locks[os.path.realpath(path)] = reason
    for w in rows:
        w.locked = locks.get(os.path.realpath(w.path), "")
    return rows


def gather(cfg: dict, roots: Sequence[str], sizes: bool, detail: bool = True,
           paths: Optional[Sequence[str]] = None) -> List[Worktree]:
    # An explicit --path is authoritative scope, not a filter over whatever the
    # configured roots happened to include. Otherwise asking to clean one
    # worktree by its absolute path answers "nothing found" whenever that path
    # sits outside your roots — which reads as "there is nothing to reclaim".
    if paths:
        gitdirs = []
        for p in paths:
            cd = common_dir(os.path.expanduser(p))
            if cd and cd not in gitdirs:
                gitdirs.append(cd)
        if not gitdirs:
            die("none of those paths are inside a git repository")
    else:
        gitdirs = find_repos(roots) if roots else []
        if not gitdirs:
            cd = common_dir(os.getcwd())
            if not cd:
                # Raised, not died. "Nobody has said where the repos are" is a
                # state this tool knows how to get out of, and a caller with a
                # window to draw needs to tell it apart from a tool that is
                # broken. A terminal still gets the sentence, because in a
                # terminal `run this command` is the right next move.
                raise NotConfigured(
                    "not inside a git repository, and no roots configured.\n"
                    "       run `ws config --init` to find them for you.")
            gitdirs = [cd]

    wts: List[Worktree] = []
    # Twenty-seven repos take about twelve seconds, most of it waiting on the
    # forge. Printing nothing for twelve seconds is indistinguishable from
    # having done nothing at all, which is how a working tool gets reported as
    # broken. The spinner costs nothing and removes the ambiguity.
    spin = Spinner(f"reading {len(gitdirs)} repo{'s' if len(gitdirs) != 1 else ''}",
                   total=len(gitdirs))
    # Network-bound, so the useful width is the number of repos, not of cores.
    with futures.ThreadPoolExecutor(max_workers=min(16, max(4, len(gitdirs)))) as pool:
        for res in pool.map(lambda g: scan_repo(g, cfg, sizes and detail), gitdirs):
            wts.extend(res)
            spin.step()
    spin.done()
    # Drop worktrees that no longer exist, or the file grows forever.
    for gone in [k for k in _state if not os.path.isdir(k)]:
        _state.pop(gone, None)
    save_state()

    if paths:
        wanted = {os.path.realpath(os.path.expanduser(p)) for p in paths}
        wts = [w for w in wts if os.path.realpath(w.path) in wanted]

    if sizes and wts:
        spin = Spinner(f"measuring {len(wts)} worktrees", total=len(wts))
        with futures.ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(lambda w: (measure(w, detail), spin.tick()), wts))
        spin.done()
        save_size_cache()

    for w in wts:
        if w.uncertain:
            NOTICES.append(("local", w.repo, f"{w.name}: {w.uncertain}"))
    wts.sort(key=lambda w: (ORDER.index(w.status) if w.status in ORDER else 99,
                            -w.last_commit))
    return wts


# ─────────────────────────────────────────────────────────────────────────────
# Output
# ─────────────────────────────────────────────────────────────────────────────

# Progress, for a caller that is not a terminal.
#
# The app runs this file as a subprocess and otherwise has no way at all to
# know how far into a ninety-second walk it is; an indeterminate spinner over
# a minute and a half is indistinguishable from a hang.
#
# On stderr, never stdout: `--json` captures the whole of stdout into the
# plan's `text`, so a progress line written there would arrive at the end,
# inside a string, which is the one place it is no use.
#
# Opt-in, not "whenever stderr is not a terminal". That test is true of every
# pipe, so `ws --json agent | jq` would start printing sixty lines of
# progress into a terminal that never asked for any — a caller that wants it
# says so.
# A run is not one bar, it is several. Reading every repo, measuring every
# worktree and removing what you approved are separate passes with separate
# totals, and the second cannot even be *counted* until the first has finished
# — you do not know how many worktrees there are until you have read the repos.
#
# So the line carries which pass it is. A bar that empties and starts again
# under the same heading is the single most reliable way to look broken; the
# same bar under "Step 2 of 3 · measuring 56 worktrees" is just a bar. The
# alternative — one bar weighted across all passes — would be a worse lie:
# reading 27 repos is four seconds and measuring 56 worktrees is eighty, so
# any weighting by item count sprints to a third and then appears to hang.
PROGRESS = "wt-progress"
_progress_on = False
_steps = 1          # how many passes this command will make
_step = 0           # which one is running, 1-based


def set_progress(on: bool, steps: int = 1) -> None:
    global _progress_on, _steps, _step
    _progress_on = bool(on)
    _steps = max(1, steps)
    _step = 0
    # Say the shape before doing any of it. The reader draws one segment per
    # pass, and without this it learns there are three only when the first
    # count arrives — so the bar is drawn once as a single segment and then
    # re-laid-out as three, a second into a ninety-second wait. A total of 0
    # is the honest opening position: the shape is known, the size of the
    # first pass is not. No label: the reader has its own opening words and
    # they are better than any this can supply before it has looked at
    # anything ("Nothing has changed yet", not "starting").
    progress(0, 0)


def begin_step() -> int:
    """Start the next pass. Called once per bar, before any of its work."""
    global _step
    _step += 1
    return _step


def progress(done: int, total: int, label: str = "") -> None:
    if not _progress_on:
        return
    sys.stderr.write(f"{PROGRESS} {done} {total} {max(_step, 1)} {_steps} {label}\n")
    sys.stderr.flush()


class Spinner:
    FRAMES = "|/-\\"

    def __init__(self, label: str, total: int = 0):
        self.label, self.n, self.total = label, 0, total
        self.on = sys.stderr.isatty()
        # Every caller of tick() is a thread pool. `self.n += 1` is a read, an
        # add and a write, and the interpreter can switch threads between any
        # two of them — so two workers read 14, both write 15, and one unit of
        # work is lost. Worse for the reader: each thread then *reports* the
        # count it happens to hold, so the bar goes 12, 18, 15 and jumps
        # backwards. Measured on a real run: one backwards jump in 56.
        self._lock = threading.Lock()
        begin_step()

    def tick(self) -> None:
        """One unit of fine-grained work; reported every few so it is not all
        cursor writes."""
        self._bump(every=3)

    def step(self) -> None:
        """One unit of coarse work — reported every time. A spinner that moves
        on every third of twenty-seven steps reads as a stuck spinner, which is
        worse than showing none at all."""
        self._bump(every=1)

    def _bump(self, every: int) -> None:
        # The count and the report are one critical section, not two. Bumping
        # under the lock and reporting outside it fixes the arithmetic and
        # leaves the ordering just as wrong.
        with self._lock:
            self.n += 1
            if self.n % every == 0:
                self._report()

    def _report(self) -> None:
        if self.on:
            f = self.FRAMES[self.n % len(self.FRAMES)]
            sys.stderr.write(f"\r{C.dim}{f} {self.label}… {self.n}{C.off}   ")
            sys.stderr.flush()
        else:
            progress(self.n, self.total, self.label)

    def done(self) -> None:
        if self.on:
            sys.stderr.write("\r" + " " * (len(self.label) + 24) + "\r")
            sys.stderr.flush()
        else:
            with self._lock:
                progress(self.total or self.n, self.total or self.n, self.label)


def die(msg: str, code: int = 2):
    print(f"{C.red}ws: {msg}{C.off}", file=sys.stderr)
    sys.exit(code)


def bar(frac: float, width: int = 12) -> str:
    frac = max(0.0, min(1.0, frac))
    full = int(frac * width)
    rest = frac * width - full
    tip = "" if rest < 0.25 else ("." if rest < 0.75 else "|")
    return ("#" * full + tip).ljust(width)


def pr_cell(w: Worktree) -> str:
    if not w.pr:
        return ""
    p = w.pr
    bits = [f"#{p.number}"]
    if p.state == "MERGED":
        return " ".join(bits + ["merged"])
    if p.draft:
        bits.append("draft")
    if p.review == "CHANGES_REQUESTED":
        bits.append("changes")
    elif p.review == "APPROVED":
        bits.append("approved")
    if p.distinct_failing:
        shown = p.distinct_failing[0]
        extra = f"+{len(p.distinct_failing)-1}" if len(p.distinct_failing) > 1 else ""
        bits.append(f"x {shown[:22]}{extra}")
    elif p.endemic:
        bits.append(f"x{len(p.endemic)} repo-wide")
    elif p.checks == "pending":
        bits.append("...")
    elif p.checks == "none":
        bits.append("no ci")
    return " ".join(bits)


def active_account() -> str:
    rc, out, _ = sh(["gh", "api", "user", "--jq", ".login"], timeout=10)
    return out if rc == 0 and out else ""


def asked_accounts() -> str:
    """Who was asked, for the notice. Naming only the active account was the
    misleading part: it implied there was one, and the reader's next move was
    to go and switch it — which would have made the other half invisible
    instead."""
    logins = [login for login, _ in gh_accounts()]
    if not logins:
        return active_account()
    return ", ".join(logins)


def print_notices() -> None:
    if not NOTICES:
        return
    seen = list(dict.fromkeys(NOTICES))
    unseen = sorted({n[1] for n in seen if n[0] == "unseen"})
    other = [n for n in seen if n[0] != "unseen"]
    print()
    if unseen:
        who = asked_accounts()
        n = len(gh_accounts())
        listed = ", ".join(unseen[:5]) + ("…" if len(unseen) > 5 else "")
        which = "any signed-in GitHub account" if n > 1 else "the active GitHub account"
        print(f"{C.yellow}!{C.off} {C.dim}{len(unseen)} repos are not visible to "
              f"{which}{f' ({who})' if who else ''}: {listed}{C.off}")
        print(f"{C.dim}  their branches show local state only — "
              + ("`gh auth login` with an account that can see them."
                 if n > 1 else
                 "`gh auth login` to add the account that owns them.")
              + f"{C.off}")
    for _, repo, detail in other[:3]:
        print(f"{C.yellow}!{C.off} {C.dim}{repo}: {detail}{C.off}")
    if len(other) > 3:
        print(f"{C.dim}  …and {len(other)-3} more{C.off}")


def render_table(wts: List[Worktree], show_size: bool, multi_repo: bool) -> None:
    if not wts:
        print(f"{C.dim}nothing in flight.{C.off}")
        return

    rows = []
    for w in wts:
        delta = f"+{w.ahead}/-{w.behind}" if w.base != "(none)" else "?"
        dirty = "clean" if w.clean else f"{w.dirty}*"
        if w.unpushed > 0:
            dirty += f" {w.unpushed}^"
        rows.append({
            "g": GLYPH.get(w.status, "?"), "status": w.status,
            "repo": w.repo if multi_repo else "",
            "branch": w.name, "delta": delta, "dirty": dirty,
            "age": f"{w.age_days}d" if w.age_days < 9999 else "—",
            "pr": pr_cell(w),
            "size": human(w.size_kb) if show_size else "",
            "reclaim": human(w.reclaim_kb) if show_size and w.reclaim_kb > 0 else "",
        })

    def wid(k, lo=0):
        return max([lo] + [len(r[k]) for r in rows])

    w_status, w_repo = wid("status"), wid("repo")
    w_branch = min(max(wid("branch"), 6), 44)
    w_delta, w_age = wid("delta"), wid("age")
    w_dirty = max(wid("dirty"), len("*CHANGED ^UNPUSHED"))
    w_size, w_rec = wid("size"), wid("reclaim")

    # The column goes away entirely with one repo in view, header included.
    # A REPO heading over a column of blanks is a column that failed to fill,
    # and the two spaces it still reserved put a visible gutter mid-row.
    repo_hdr = f"{'REPO':<{w_repo}}  " if multi_repo else ""
    hdr = (f"  {'STATUS':<{w_status}}  {repo_hdr}{'BRANCH':<{w_branch}}  "
           f"{'±BASE':>{w_delta}}  {'*CHANGED ^UNPUSHED':<{w_dirty}}  {'AGE':>{w_age}}")
    if show_size:
        hdr += f"  {'SIZE':>{w_size}}  {'FREE':>{w_rec}}"
    hdr += "  PR"
    print(f"{C.dim}{hdr.rstrip()}{C.off}")

    for w, r in zip(wts, rows):
        col = COLOR.get(w.status, "")
        branch = r["branch"]
        if len(branch) > w_branch:
            branch = "…" + branch[-(w_branch - 1):]
        repo = f"{C.dim}{r['repo']:<{w_repo}}{C.off}  " if multi_repo else ""
        line = (f"{col}{r['g']} {r['status']:<{w_status}}{C.off}  "
                f"{repo}"
                f"{branch:<{w_branch}}  "
                f"{C.dim}{r['delta']:>{w_delta}}{C.off}  "
                f"{r['dirty']:<{w_dirty}}  "
                f"{C.dim}{r['age']:>{w_age}}{C.off}")
        if show_size:
            line += f"  {r['size']:>{w_size}}  {C.green}{r['reclaim']:>{w_rec}}{C.off}"
        if r["pr"]:
            line += f"  {C.dim}{r['pr']}{C.off}"
        print(line.rstrip())

    counts = Counter(w.status for w in wts)
    summary = "  ".join(
        f"{COLOR.get(s,'')}{counts[s]} {s}{C.off}" for s in ORDER if counts.get(s)
    )
    print(f"\n{summary}")
    hint = next((f"{MEANING[s]} — {counts[s]} of them" for s in (BLOCKED, REVIEW, STALE)
                 if counts.get(s)), None)
    if hint:
        print(f"{C.dim}{hint}{C.off}")
    print_notices()


def render_size(wts: List[Worktree], detailed: bool = True) -> None:
    sized = [w for w in wts if w.size_kb > 0]
    if not sized:
        print(f"{C.dim}nothing measurable.{C.off}")
        return
    sized.sort(key=lambda w: -w.size_kb)
    total = sum(w.size_kb for w in sized)
    reclaim_total = sum(max(w.reclaim_kb, 0) for w in sized)
    biggest = sized[0].size_kb

    w_repo = max(len(w.repo) for w in sized)
    w_br = min(max(len(w.name) for w in sized), 38)
    print(f"{C.dim}  {'REPO':<{w_repo}}  {'BRANCH':<{w_br}}  {'SIZE':>7}  "
          f"{'RECLAIMABLE':>11}  {'STATUS':<8}{C.off}")
    for w in sized:
        name = w.name if len(w.name) <= w_br else "…" + w.name[-(w_br - 1):]
        frac = w.size_kb / biggest if biggest else 0
        rec = human(w.reclaim_kb) if w.reclaim_kb > 0 else ("" if detailed else "—")
        pct = f"{100*w.reclaim_kb/w.size_kb:.0f}%" if w.reclaim_kb > 0 and w.size_kb else ""
        print(f"  {C.dim}{w.repo:<{w_repo}}{C.off}  {name:<{w_br}}  "
              f"{human(w.size_kb):>7}  {C.green}{rec:>7}{C.off} {C.dim}{pct:>3}{C.off}  "
              f"{COLOR.get(w.status,'')}{w.status:<8}{C.off} {C.dim}{bar(frac)}{C.off}")

    tail = (f"{C.green}{human(reclaim_total)} reclaimable{C.off} "
            f"{C.dim}({100*reclaim_total/total:.0f}%){C.off}" if detailed
            else f"{C.dim}reclaimable not measured (--fast){C.off}")
    print(f"\n  {C.bold}{human(total)}{C.off} across {len(sized)} worktrees   {tail}")

    reapable = [w for w in sized if w.status in (MERGED, EMPTY)]
    if reapable:
        kb = sum(w.size_kb for w in reapable)
        print(f"  {C.dim}{len(reapable)} finished worktrees hold {human(kb)} — "
              f"preview eligibility with `ws reap`{C.off}")
    precious = sorted({p for w in sized for p in w.precious_hits})
    if precious:
        shown = ", ".join(precious[:4]) + ("…" if len(precious) > 4 else "")
        print(f"  {C.dim}protected from cleanup: {shown}{C.off}")
    unknown = sorted({p for w in sized for p in w.unknown_paths})
    if unknown:
        print(f"  {C.dim}{len(unknown)} ignored paths not recognised either way "
              f"(left alone; `ws clean --list-unknown` to see them){C.off}")
    print_notices()


# ─────────────────────────────────────────────────────────────────────────────
# Verbs that write
#
# Two rules, both absolute:
#   1. Never remove a worktree by deleting its directory tree directly.
#      `git worktree remove` keeps git's own metadata consistent; deleting the
#      tree by hand leaves a registration pointing at nothing, and a repo that
#      needs pruning before it makes sense again.
#   2. Never delete an ignored path we have not affirmatively recognised.
#      Unknown stays on disk. The cost of a wrong guess is unrecoverable.
# ─────────────────────────────────────────────────────────────────────────────

def only(wts: List[Worktree], args) -> List[Worktree]:
    """Narrow to the paths asked for, matched exactly after resolving symlinks.

    A substring match here would be a quiet way to delete the wrong thing when
    one worktree's path is a prefix of another's.
    """
    wanted = getattr(args, "path", None)
    if not wanted:
        return wts
    canon = {os.path.realpath(os.path.expanduser(p)) for p in wanted}
    return [w for w in wts if os.path.realpath(w.path) in canon]


def ignored_by_kind(w: Worktree) -> Tuple[List[str], List[str]]:
    """(precious, unknown) ignored paths in a worktree, read now if not already.

    `reap` removes the whole directory, ignored files included - and
    `git worktree remove` does that without --force, because ignored files are
    not "untracked" to it. So the classifier that protects `.env` from `clean`
    has to be consulted here too, or the verb that deletes the most is the one
    verb that never looked.
    """
    if not w.ignored_scanned and not (w.precious_hits or w.unknown_paths or w.reclaim_paths):
        try:
            entries = ignored_entries(w.path)
        except OSError as e:
            w.uncertain = w.uncertain or str(e)
            return w.precious_hits, w.unknown_paths
        for entry in entries:
            record_ignored(w, entry)
    w.ignored_scanned = True
    return w.precious_hits, w.unknown_paths


def plan_hash(kind: str, items: Sequence[str]) -> str:
    """The identity of a plan: what it would touch, and nothing else.

    The confirm sheet approves a *set*, not a filter. Re-running the filter
    at commit time would delete whatever had entered scope since the preview
    - a dist/ a build just wrote, a worktree whose status flipped - without
    it ever having been shown. So a preview carries this hash, the commit
    presents it back, and a mismatch is refused: review again, delete nothing.
    """
    h = hashlib.sha1(kind.encode())
    for item in sorted(items):
        h.update(b"\0" + item.encode("utf-8", "surrogateescape"))
    return h.hexdigest()[:20]


def with_plan_json(kind: str, args, body) -> int:
    """Run a verb, and with --json wrap its text in a machine-readable plan."""
    if not getattr(args, "json", False):
        return body({})
    plan: dict = {}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = body(plan)
    plan.update(kind=kind, text=buf.getvalue(), rc=rc)
    plan.setdefault("paths", [])
    plan.setdefault("plan", plan_hash(kind, []))
    print(json.dumps(plan))
    return rc


def plan_mismatch(kind: str, args, actual: str) -> bool:
    """True, having said so, when the commit's plan is not the one reviewed.

    Asked as soon as the set is known, and before anything is said about it —
    including before "nothing to do". A set that has *emptied* since the
    preview is precisely the case this hash exists to catch: something else
    removed what was approved, and answering rc=0 there tells the caller its
    own plan went through.
    """
    if not getattr(args, "yes", False):
        return False                     # a dry run commits nothing to compare
    wanted = getattr(args, "plan", None)
    if not wanted or wanted == actual:
        return False
    did = {"reap": "removed", "push": "pushed"}.get(kind, "deleted")
    print(f"{C.red}the plan changed since it was reviewed — nothing {did}.{C.off} "
          f"{C.dim}review it again.{C.off}")
    return True


KEEP_UNKNOWN_KB = 100 * 1024    # past this, unclassified files are refused, not copied


def kept_root() -> Path:
    """Where `reap` sets aside the files git cannot give back.

    Not the cache: `config --clear-cache` removes every file there, and the
    copies in here may be the only ones.
    """
    base = os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share")
    return Path(base) / "wt-manager" / "kept"


def verify_copy(src: str, dst: str) -> bool:
    """Verify every file byte and link target; refuse unsupported file kinds."""
    import stat
    source_mode, dest_mode = os.lstat(src).st_mode, os.lstat(dst).st_mode
    if stat.S_IFMT(source_mode) != stat.S_IFMT(dest_mode):
        return False
    if stat.S_ISLNK(source_mode):
        return os.readlink(src) == os.readlink(dst)
    if stat.S_ISDIR(source_mode):
        source_names, dest_names = set(os.listdir(src)), set(os.listdir(dst))
        return source_names == dest_names and all(
            verify_copy(os.path.join(src, name), os.path.join(dst, name))
            for name in source_names)
    if stat.S_ISREG(source_mode):
        # Do not use filecmp's metadata cache: unchanged size/mtime is not
        # evidence of unchanged contents, especially during a concurrent write.
        with open(src, "rb") as original, open(dst, "rb") as copied:
            while True:
                left, right = original.read(1024 * 1024), copied.read(1024 * 1024)
                if left != right:
                    return False
                if not left:
                    return True
    return False


def kept_dest(w: Worktree) -> Path:
    """The one kept folder for one deleted worktree: its set-aside files and,
    when its edits went to a rescue branch, the record of that, together.
    Two folders per deletion read as two things lost in Kept files."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", w.name).strip("-") or "worktree"
    dest = kept_root() / w.repo / f"{slug}-{time.strftime('%Y%m%d-%H%M%S')}"
    n = 1
    while dest.exists():
        n += 1
        dest = dest.with_name(f"{dest.name.rsplit('~', 1)[0]}~{n}")
    return dest


def keep_precious(w: Worktree, entries: Sequence[str], on_progress=None,
                  dest: Optional[Path] = None) -> Tuple[Optional[Path], str]:
    """Copy precious and unclassified paths out of a worktree before it goes.
    Returns (where, error).

    This is what makes `reap` able to act at all. Measured here: all thirteen
    finished worktrees held a `.env.local`, every copy different, so refusing
    them was correct and left the verb with nothing it would ever remove. The
    files are not the reason to keep the worktree; they are the reason to keep
    the files. Every copy is compared byte for byte before anything is removed.
    """
    root = kept_root()
    dest = dest or kept_dest(w)
    existed = dest.exists()
    # `dist/.env` is listed beside `dist/` when the folder is kept too; the
    # folder's copy already holds it.
    rels = sorted({e.rstrip("/") for e in entries})
    rels = [r for r in rels if not any(r.startswith(o + "/") for o in rels if o != r)]
    written: List[Path] = []
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for d in (root, root / w.repo, dest):
            os.chmod(d, 0o700)      # these are secrets; nobody else reads them
        for kept_count, rel in enumerate(rels):
            if on_progress:
                on_progress(kept_count, len(rels))
            src, dst = os.path.join(w.path, rel), dest / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            written.append(dest / rel.split("/", 1)[0])
            if os.path.islink(src):
                os.symlink(os.readlink(src), dst)
            elif os.path.isdir(src):
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)
            if not verify_copy(src, str(dst)):
                raise OSError(f"{rel} did not copy exactly")
        (dest / "FROM.txt").write_text(
            f"worktree: {w.path}\nbranch: {w.name}\n"
            f"kept: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    except (OSError, shutil.Error) as e:
        # Undo only this copy: a rescue record already in the folder stays,
        # since its branch stays too.
        if not existed:
            shutil.rmtree(dest, ignore_errors=True)
        else:
            for p in set(written) | {dest / "FROM.txt"}:
                if p.is_dir() and not p.is_symlink():
                    shutil.rmtree(p, ignore_errors=True)
                elif p.exists() or p.is_symlink():
                    with contextlib.suppress(OSError):
                        p.unlink()
        return None, str(e)
    return dest, ""


def changed_files(w: Worktree) -> Optional[List[str]]:
    """Every uncommitted path a forced removal would lose, sorted: tracked
    edits (staged or not) and untracked files, one by one. None when git
    cannot say, which is never treated as "nothing"."""
    # Not through git(): it strips the output, and a porcelain line can start
    # with a space (" M path"), so the first path came out one letter short.
    try:
        r = subprocess.run(["git", "-C", w.path, "status", "--porcelain=v1", "-z",
                            "--untracked-files=all"], capture_output=True, timeout=60,
                           env={**os.environ, **GIT_ENV})
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    files, parts = set(), r.stdout.decode("utf-8", "surrogateescape").split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if len(entry) < 4:
            continue
        xy, path = entry[:2], entry[3:]
        if xy[0] in "RC":
            i += 1           # the rename's source follows; the change is the new path
        if xy == " D" or xy == "D ":
            continue         # git still has it: nothing to lose
        files.add(path)
    return sorted(files)


# Stored names keep the old product name on purpose: the rename to work-state
# (`ws`) changed what people type and see, never where their data already is.
RESCUE_REFS = "refs/wt-manager/rescue"


def rescue_commit(w: Worktree, head: str) -> Tuple[Optional[str], str]:
    """One commit holding the folder exactly as it stands: every tracked edit
    and every untracked file git does not ignore, on top of HEAD. Built through
    a throwaway index, so the folder's own index and files are not touched.
    Its ancestry is HEAD's, so commits on no branch are held by it too."""
    tmpdir = tempfile.mkdtemp(prefix="wt-rescue-")
    index = os.path.join(tmpdir, "index")
    env = {**GIT_ENV, "GIT_INDEX_FILE": index,
           "GIT_AUTHOR_NAME": "wt-manager", "GIT_AUTHOR_EMAIL": "wt-manager@localhost",
           "GIT_COMMITTER_NAME": "wt-manager", "GIT_COMMITTER_EMAIL": "wt-manager@localhost"}
    try:
        for step in (["read-tree", head], ["add", "-A", "."]):
            rc, _, err = sh(["git", "-C", w.path] + step, timeout=300, env=env)
            if rc != 0:
                return None, f"git {step[0]} failed: " + (err.splitlines()[-1][:80] if err else str(rc))
        rc, tree, err = sh(["git", "-C", w.path, "write-tree"], timeout=120, env=env)
        if rc != 0 or not tree:
            return None, "git write-tree failed: " + err[:80]
        rc, commit, err = sh(["git", "-C", w.path, "commit-tree", tree, "-p", head, "-m",
                              f"wt-manager rescue: {w.repo}/{w.name}\n\n"
                              f"The folder {w.path} as it stood when it was deleted."],
                             timeout=60, env=env)
        if rc != 0 or not commit:
            return None, "git commit-tree failed: " + err[:80]
        return commit, ""
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def drop_empty_kept() -> int:
    """Remove per-repo folders in the kept root that hold no set any more.
    Sets are trashed or expired one at a time from the app, and each left its
    repo's folder behind, empty. Only empty folders, one level down."""
    gone = 0
    try:
        repos = list(kept_root().iterdir())
    except OSError:
        return 0
    for repo in repos:
        try:
            if repo.is_dir() and not repo.is_symlink() and only_finder_litter(str(repo)):
                with contextlib.suppress(FileNotFoundError):
                    (repo / ".DS_Store").unlink()
                repo.rmdir()
                gone += 1
        except OSError:
            continue
    return gone


def sweep_rescues(gitdir: str, repo: str, days: int = 7) -> int:
    """Delete rescue branches whose record in the kept folder is gone: the
    record is what the app lists and expires, and a rescue nobody can see is
    kept for ever. Only ones older than `days`, and only when this repo's kept
    folder exists at all, so a kept folder that moved loses nothing."""
    home = kept_root() / repo
    if not home.is_dir():
        return 0
    try:
        # `save_changes` maps `~N` collision suffixes to `-N` in ref names.
        kept_ref_names = {entry.name.replace("~", "-") for entry in home.iterdir()}
    except OSError:
        return 0
    rc, out, _ = git(["for-each-ref", "--format=%(refname) %(committerdate:unix)", RESCUE_REFS + "/"],
                     gitdir=gitdir)
    gone = 0
    for line in out.splitlines() if rc == 0 else []:
        ref, _, stamp = line.rpartition(" ")
        if not ref or not stamp.isdigit() or time.time() - int(stamp) < days * 86400:
            continue
        if ref.rsplit("/", 1)[-1] in kept_ref_names:
            continue
        if git(["update-ref", "-d", ref], gitdir=gitdir)[0] == 0:
            gone += 1
    return gone


def save_changes(w: Worktree, files: Sequence[str], bundle: bool = False,
                 dest: Optional[Path] = None) -> Tuple[Optional[Path], str]:
    """Save what `git worktree remove --force` would destroy, inside the repo:
    one rescue commit of the folder as it stands (tracked edits, untracked
    files, and through its ancestry any commits on no branch), under
    refs/wt-manager/rescue. The kept folder gets only the record that says how
    to put it back. Returns (where, error); nothing is removed unless this
    succeeded."""
    dest = dest or kept_dest(w)
    rc, head, _ = git(["rev-parse", "HEAD"], cwd=w.path)
    if rc != 0 or not head:
        return None, "cannot read HEAD"
    # A rescue is needed when something exists only in the folder: edits,
    # untracked files, or commits nothing else points at.
    ref = ""
    if files or bundle:
        commit, err = rescue_commit(w, head)
        if commit is None:
            return None, err
        ref = f"{RESCUE_REFS}/{dest.name.replace('~', '-')}"
        rc, _, err = git(["update-ref", ref, commit], cwd=w.path)
        # Read back through the ref: the commit must be there, and hold HEAD.
        if rc != 0 or git(["rev-parse", "--verify", "--quiet", ref + "^{commit}"], cwd=w.path)[1] != commit \
                or git(["merge-base", "--is-ancestor", head, ref], cwd=w.path)[0] != 0:
            git(["update-ref", "-d", ref], cwd=w.path)
            return None, "could not record the rescue branch: " + (err or "verify failed")[:80]
    try:
        dest.mkdir(parents=True, exist_ok=True)
        for d in (kept_root(), dest.parent, dest):
            os.chmod(d, 0o700)
        (dest / "RESTORE.txt").write_text(
            f"worktree: {w.path}\nbranch: {w.name}\ncommit: {head}\n"
            f"pr: #{w.pr.number if w.pr else '?'}\n"
            f"saved: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"files: {len(files)}\n"
            # Only the steps for what was saved: a branch-only record has no
            # rescue, and pointing at one that is not there reads as a failure.
            + (f"rescue: {ref}\n"
               "\nEverything that was only in the folder is in that rescue branch,\n"
               "inside the repository. To put it back, from the repository:\n"
               f"  git worktree add <new-path> {ref}\n"
               "The edits come back as one commit on top of the original. To have\n"
               "them uncommitted again, as they were:\n"
               "  cd <new-path> && git reset HEAD~1\n"
               "To throw the rescue away:\n"
               f"  git update-ref -d {ref}\n"
               if ref else "")
            # Once the folder is gone wt-manager no longer shows the branch,
            # so the commits it still holds are named here.
            + (f"\n{w.unpushed} commit{'s' if w.unpushed != 1 else ''} on no remote "
               f"{'stay' if w.unpushed != 1 else 'stays'} on "
               f"branch {w.branch}" + (":\n" + "".join(f"  - {c}\n" for c in w.solo_log)
                                       if w.solo_log else ".\n")
               + f"To work on them again:  git worktree add <new-path> {w.branch}\n"
               if w.branch and w.unpushed > 0 and not w.landed else ""))
    except OSError as e:
        if ref:
            git(["update-ref", "-d", ref], cwd=w.path)
        return None, str(e)
    return dest, ""


def fetch_quietly(gitdir: str, timeout: int = 8) -> bool:
    """One capped, promptless `git fetch --prune`. False when it did not finish;
    the review then runs on what was already known, and says so."""
    rc, _, err = sh(["git", "--git-dir", gitdir, "fetch", "--prune", "--quiet", "--no-tags"],
                    timeout=timeout, env={**GIT_ENV, "GIT_TERMINAL_PROMPT": "0"})
    if rc != 0:
        why = "timed out" if rc == 124 else (err.splitlines()[0][:120] if err else f"git exited {rc}")
        NOTICES.append(("other", Path(gitdir).parent.name,
                        f"could not check the remote before the review ({why}); using what was last fetched"))
    return rc == 0


def main_checkout(w: Worktree) -> Optional[str]:
    """The repo's main checkout, or None for a bare repo."""
    if not w.repo_id or os.path.basename(w.repo_id) != ".git":
        return None
    return os.path.dirname(w.repo_id)


_ENV_NAME = re.compile(r"^\.env($|\..*)|.*\.env$|^\.envrc$", re.I)
# Keys a setup hook writes into each worktree's copy of an env file, per
# machine (config `derived_keys`): a dev-server port, say. Two copies that
# differ only in those keys hold the same configuration.
DERIVED_KEYS: set = set()


def _env_settings(path: str) -> Optional[List[str]]:
    """An env file's settings in order: no blank lines, no comments, no keys
    a setup hook derives. None when it cannot be read as text."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(1024 * 1024 + 1)
    except OSError:
        return None
    if len(raw) > 1024 * 1024 or b"\0" in raw:
        return None
    lines = [l.strip() for l in raw.decode("utf-8", "surrogateescape").splitlines()]
    out: List[str] = []
    for i, s in enumerate(lines):
        if not s:
            continue
        if s.startswith("#"):
            # A commented-out key may be the only copy of that key: comments
            # count, except a hook's note directly above a key it derives.
            nxt = next((l for l in lines[i + 1:] if l), "")
            if not (DERIVED_KEYS and _env_key(nxt) in DERIVED_KEYS and not nxt.startswith("#")):
                out.append(s)
            continue
        value = s.split("=", 1)[1].strip() if "=" in s else ""
        if value[:1] in ("'", '"') and (len(value) < 2 or value[-1] != value[0]):
            return None              # a multi-line value: only bytes can say
        if _env_key(s) in DERIVED_KEYS:
            continue
        out.append(s)
    return out


def _env_key(line: str) -> str:
    s = line[7:].lstrip() if line.startswith("export ") else line
    return s.split("=", 1)[0].strip()


def same_content(here: str, there: str) -> bool:
    """Whether `there` already holds everything `here` does.

    Plain files byte for byte; env files setting for setting, so a copy a
    setup hook appended a comment and a port to is still the same copy;
    folders file for file through `verify_copy`. A link counts only when it
    points at `there` itself.
    """
    try:
        if os.path.islink(here):
            return os.path.lexists(there) and os.path.realpath(here) == os.path.realpath(there)
        # One file reached two ways (a linked parent folder, another case) is
        # one copy, about to go with the folder: never its own backup.
        if canonical(here) == canonical(there) or (
                os.path.exists(there) and os.path.samefile(here, there)):
            return False
        if os.path.islink(there) or not os.path.lexists(there):
            return False
        if os.path.isdir(here):
            return os.path.isdir(there) and verify_copy(here, there)
        if not (os.path.isfile(here) and os.path.isfile(there)):
            return False
        import filecmp
        if filecmp.cmp(here, there, shallow=False):
            return True
        if _ENV_NAME.match(os.path.basename(here)):
            a, b = _env_settings(here), _env_settings(there)
            return a is not None and a == b
        return False
    except (OSError, RecursionError):
        return False


_checkout_cache: Dict[str, List[str]] = {}


def repo_checkouts(gitdir: str) -> List[str]:
    """Every checkout of one repository that exists on disk, main first."""
    if gitdir in _checkout_cache:
        return _checkout_cache[gitdir]
    rc, out, _ = git(["worktree", "list", "--porcelain"], gitdir=gitdir)
    paths = []
    if rc == 0:
        for line in out.splitlines():
            if line.startswith("worktree ") and os.path.isdir(line[9:]):
                paths.append(line[9:])
    _checkout_cache[gitdir] = paths
    return paths


def copy_elsewhere(w: Worktree, entry: str, exclude: Sequence[str] = ()) -> Optional[str]:
    """Another live checkout of the same repo that already holds this path's
    contents, or None.

    Agents and setup hooks copy `.env` and its kin from the main checkout,
    or from whichever sibling has one, into each worktree they make. Setting
    such a copy aside saves nothing that is not already on disk, and filled
    the kept folder with one file many times over. `exclude` names checkouts
    that are going in the same run: two copies that are each other's only
    backup are not backups.
    """
    if not w.repo_id:
        return None
    me = canonical(w.path)
    gone = {canonical(p) for p in exclude}
    for other in repo_checkouts(w.repo_id):
        real = canonical(other)
        if real == me or real in gone:
            continue
        if same_content(os.path.join(w.path, entry), os.path.join(other, entry)):
            return other
    return None


def same_in_main(w: Worktree, entry: str) -> bool:
    """Whether the main checkout already holds this path's contents."""
    main = main_checkout(w)
    if not main or os.path.realpath(main) == os.path.realpath(w.path):
        return False
    return same_content(os.path.join(w.path, entry), os.path.join(main, entry))


def branch_is_done(w: Worktree) -> bool:
    """Whether deleting this branch with its folder loses nothing.

    True when its pull request merged with every commit inside what merged,
    or when it has no commit of its own at all. Never the base branch, and
    never anything with a commit that exists only here.
    """
    if not w.branch or w.is_base or w.primary:
        return False
    if w.unpushed > 0 and not w.landed:
        return False
    merged = w.pr is not None and w.pr.state == "MERGED"
    return merged or (w.base_source != "unresolved" and w.ahead == 0)


# How long a folder with nothing of its own is left alone before it is called
# abandoned. The same week `_folder_verdict` gives any folder you touched.
FRESH_DAYS = 7


def finished(w: Worktree) -> bool:
    return w.status in (MERGED, EMPTY) or (w.pr is not None and w.pr.state == "MERGED")


def merged_leftovers(w: Worktree) -> bool:
    """A merged PR whose every commit is inside what merged, held back only by
    edits nobody committed.

    The PR is the evidence the work is over. Commits made after the merge are
    not leftovers but new work, so any unlanded commit rules this out; those
    stay behind `--force`, which the app never passes.
    """
    return (w.pr is not None and w.pr.state == "MERGED" and w.would_lose > 0
            and (w.unpushed == 0 or w.landed))


def is_review_checkout(w: Worktree) -> bool:
    """True when this worktree holds a colleague's open PR with none of the
    viewer's commits on it. Missing/failed PR data is never a review checkout."""
    pr = w.pr
    if not pr or pr.state != "OPEN" or w.pr_unknown:
        return False
    if not pr.viewer or not pr.author or pr.author.lower() == pr.viewer.lower():
        return False
    return w.unpushed_mine == 0 and w.my_commits == 0


def is_named_review(w: Worktree) -> bool:
    """True when a linked worktree follows a review-checkout naming convention
    (`review/...` branch or `review-...` / `review_...` folder)."""
    if w.primary or w.is_base:
        return False
    branch = (w.branch or "").lower()
    name = os.path.basename(w.path.rstrip(os.sep)).lower()
    return branch.startswith("review/") or name.startswith(("review-", "review_"))


def is_review_folder(w: Worktree) -> bool:
    """True for a colleague's open PR checkout or a named review folder where
    none of the commits are authored by the viewer."""
    if is_review_checkout(w):
        return True
    return (is_named_review(w) and w.base_source != "unresolved"
            and w.unpushed_mine == 0 and w.my_commits == 0)


def review_leftovers(w: Worktree) -> bool:
    """A review folder held back only by local uncommitted edits (for example,
    build or IDE changes made while running someone else's PR). Saved to a
    rescue branch before removal so nothing is lost."""
    return is_review_folder(w) and w.would_lose > 0


def review_verdict(w: Worktree) -> Optional[Tuple[str, str]]:
    """Review-lifecycle verdict for a colleague's open PR checkout, or None
    when the viewer has not reviewed it yet."""
    if not is_review_checkout(w):
        return None
    pr = w.pr
    assert pr is not None
    if pr.review_done:
        return "safe", f"you reviewed PR #{pr.number} · nothing of yours here"
    if pr.viewer_reviewed_at:
        if pr.viewer_rerequested:
            return "busy", f"re-requested on PR #{pr.number}"
        if pr.last_commit_at and _parse_iso_unix(pr.last_commit_at) > _parse_iso_unix(pr.viewer_reviewed_at):
            return "busy", f"pushed since your review of PR #{pr.number}"
    return None


def on_a_remote(w: Worktree) -> bool:
    """Whether deleting this folder would lose no commit.

    True when every commit is on a remote or inside what merged, when this is
    a pure review checkout of a colleague's open PR (the commits live on the
    PR on GitHub), or when the only commits on no remote are someone else's
    and sit on a branch, which `git worktree remove` leaves in the repo. Your
    own unpushed commits are never covered: the folder is often the only
    reminder that they exist.
    """
    if w.unpushed == 0 or w.landed:
        return True
    if is_review_checkout(w):
        return True
    return bool(w.branch) and w.unpushed_mine == 0


def reap_blocker(w: Worktree, force: bool = False, discard_unknown: bool = False,
                 inspect: bool = False, discard_changes: bool = False,
                 folders: bool = False, discard_work: bool = False) -> Optional[Tuple[str, str]]:
    """One eligibility policy for the app, preview, and execution.

    `discard_work` is you saying you are done with the work in a folder. It
    passes unpushed commits, uncommitted edits and unrecognised files too
    large to set aside, all of which `_reap` saves or names first. It never
    passes what git itself refuses or cannot do safely: a main checkout,
    a lock, submodules, or an inventory that could not be read.
    """
    if w.primary:
        return "the repo's main checkout — git cannot remove it", ""
    if w.is_base:
        return f"the checkout of {w.base} itself", ""
    if w.locked:
        return lock_reason(w), ""
    # As a folder, the question is not whether the work finished but whether
    # deleting it loses anything. A branch on GitHub survives its folder.
    as_folder = folders and (on_a_remote(w) or discard_work)
    if not finished(w) and not as_folder:
        return f"{w.status} — only finished work is removed", ""
    if (w.base_source == "unresolved" or w.base == "(none)") and not as_folder:
        return "no base resolved — cannot confirm it landed", ""
    # The sweep takes "finished" on git's word, and git cannot see a session.
    # A folder you point at by name is yours to judge; its row already says
    # it is in use, and it still goes through the preview.
    if not folders and not force:
        if w.in_use:
            return "a terminal, editor or agent is open in it right now", "--force"
        # Only the folder's own clock. An empty branch's last commit is the
        # base's, which says when the base moved and nothing about this folder.
        newest = max(w.created, w.head_moved)
        if w.status == EMPTY and newest > 0:
            days = max(0, int((time.time() - newest) / 86400))
            if days <= FRESH_DAYS:
                what = "created" if w.created >= w.head_moved else "worked on"
                when = "today" if days == 0 else f"{days} day{'s' if days != 1 else ''} ago"
                return f"{what} {when} — too new to call abandoned", "--force"
    if w.unpushed > 0 and not w.landed and not force and not as_folder:
        return f"{w.unpushed} unpushed", "--force"
    saveable_edits = merged_leftovers(w) or (folders and review_leftovers(w))
    if (w.would_lose > 0 and not force and not discard_work
            and not (discard_changes and saveable_edits)):
        return (f"{w.would_lose} uncommitted",
                "--discard-changes" if saveable_edits else "--force")
    if w.has_submodules and not force:
        return "contains submodules — review and remove explicitly in Terminal", "--force"
    if inspect:
        ignored_by_kind(w)
    if w.uncertain:
        advice = (" — check access to this checkout and try again"
                  if w.uncertain.startswith("cannot verify local files")
                  else " — try again when nothing is writing to it")
        return w.uncertain + advice, ""
    if w.ignored_scanned and w.unknown_paths and not discard_unknown:
        if inspect:
            sizes = [du_kb(os.path.join(w.path, e.rstrip("/")), cache=False)
                     for e in w.unknown_paths]
            w.unknown_kb = sum(sizes) if all(k >= 0 for k in sizes) else -1
        if w.unknown_kb < 0 and not discard_work:
            return "cannot measure unclassified files safely", ""
        if w.unknown_kb > KEEP_UNKNOWN_KB and not discard_work:
            shown = ", ".join(w.unknown_paths[:3]) + ("…" if len(w.unknown_paths) > 3 else "")
            return (f"holds {human(w.unknown_kb)} of unclassified ignored files, too much "
                    f"to set aside: {shown}", "--discard-unknown")
    return None


def folder_info(w: Worktree) -> Optional[dict]:
    """The verdict below, plus whether the folder's local files were looked
    at. Only a full measure scans ignored files, so a quick refresh cannot see
    a folder of unrecognised files; the app keeps the last checked verdict
    over an unchecked one that could not have known."""
    info = _folder_verdict(w)
    if info is not None:
        info["checked"] = w.ignored_scanned
    return info


def _folder_verdict(w: Worktree) -> Optional[dict]:
    """Whether this worktree's folder can be deleted, in three words and a reason.

    `unsaved`: deleting it would lose your commits or edits. `kept`: something
    else stands in the way, such as a lock or files too large to set aside.
    `busy`: nothing would be lost, but you are still using it. `safe`: nothing
    would be lost and it looks done. The verdict is computed from the same
    blocker as `reap --folders`, so a folder called safe is one it removes.
    None for a main checkout, which is the repo itself and never a folder to
    delete.
    """
    if w.primary or w.is_base:
        return None
    m_leftovers = merged_leftovers(w)
    r_leftovers = review_leftovers(w)
    leftovers = m_leftovers or r_leftovers
    edits = 0 if leftovers else w.would_lose
    commits = 0
    if not on_a_remote(w):
        commits = w.unpushed if not w.branch else max(w.unpushed_mine, 0)
    # Whether "delete anyway" can act on it: everything but what git refuses.
    anyway = reap_blocker(w, folders=True, discard_changes=True, discard_work=True) is None
    lock = lock_info(w)
    if lock and lock["agent"] and not lock["stale"]:
        # Before "unsaved": a running session's uncommitted edits are work in
        # progress, not work forgotten, and the row should say who has it.
        doing = []
        if commits:
            doing.append(f"{commits} commit{'s' if commits != 1 else ''}")
        if edits:
            doing.append(f"{edits} edit{'s' if edits != 1 else ''}")
        return {"verdict": "agent", "anyway": False, "lock": lock,
                "reason": "an agent session holds this folder"
                          + (" · " + " and ".join(doing) + " so far" if doing else "")}
    if commits or edits:
        bits = ([f"{commits} commit{'s' if commits != 1 else ''}"] if commits else []) + \
               ([f"{edits} edit{'s' if edits != 1 else ''}"] if edits else [])
        return {"verdict": "unsaved", "reason": " and ".join(bits) + " only here", "anyway": anyway}
    blocker = reap_blocker(w, folders=True, discard_changes=True)
    if blocker:
        reason = blocker[0]
        if blocker[1] == "--discard-unknown" and w.unknown_kb > 0:
            reason = f"{human(w.unknown_kb)} of unrecognised files inside"
        return {"verdict": "kept", "reason": reason, "anyway": anyway,
                **({"lock": lock} if lock else {})}

    def _finish(verdict: str, reason: str) -> dict:
        if r_leftovers:
            n = w.would_lose
            reason = f"{reason} · {n} edit{'s' if n != 1 else ''} saved first"
        return {"verdict": verdict, "reason": reason}

    if w.in_use:
        return _finish("busy", "open in a terminal, editor or agent right now")
    pr = w.pr
    rv = review_verdict(w)
    if rv is not None:
        if r_leftovers and rv[0] == "safe" and pr is not None:
            n = w.would_lose
            return {"verdict": "safe",
                    "reason": f"you reviewed PR #{pr.number} · {n} edit{'s' if n != 1 else ''} saved first"}
        return _finish(rv[0], rv[1])
    if pr and pr.state == "OPEN":
        return _finish("busy", f"PR #{pr.number} open")
    # If this worktree was created or had its HEAD moved *after* the PR merged,
    # it is fresh work reusing a merged branch name — never skip freshness.
    if pr and pr.state == "MERGED" and pr.merged_at:
        merged_ts = _parse_iso_unix(pr.merged_at)
        newest = max(w.created, w.head_moved)
        if merged_ts > 0 and newest > merged_ts + 60:
            d, what = idle_days(w)
            if d <= FRESH_DAYS:
                return _finish("busy",
                               f"{what} today" if d == 0 else f"{what} {d} day{'s' if d != 1 else ''} ago")
    if m_leftovers:
        n = w.would_lose
        return {"verdict": "safe",
                "reason": f"PR #{pr.number} merged · {n} edit{'s' if n != 1 else ''} saved first"}
    if pr and pr.state == "MERGED":
        return {"verdict": "safe", "reason": f"PR #{pr.number} merged"}
    if w.pr_unknown:
        return _finish("busy", w.pr_unknown)
    d, what = idle_days(w)
    if d <= FRESH_DAYS:
        return _finish("busy",
                       f"{what} today" if d == 0 else f"{what} {d} day{'s' if d != 1 else ''} ago")
    if w.base_source == "unresolved" or w.base == "(none)":
        return _finish("busy", "base branch unresolved")
    if w.status in (MERGED, EMPTY) or w.ahead == 0:
        return _finish("safe", "nothing of its own" if w.status != MERGED else "merged")
    if w.unpushed > 0:
        return _finish("safe", "a colleague's commits stay on the branch")
    return _finish("safe", "on GitHub, never merged")


def _parse_iso_unix(raw: str) -> int:
    """Parse an ISO-8601 UTC timestamp like `2026-11-24T12:00:00Z` to unix seconds."""
    if not raw:
        return 0
    try:
        from datetime import datetime, timezone
        s = raw.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return 0


def removal_info(w: Worktree) -> dict:
    blocker = reap_blocker(w)
    if blocker and blocker[1] == "--discard-changes":
        # Past the edits, the next thing in the way, if any, is the reason.
        blocker = reap_blocker(w, discard_changes=True)
    if blocker is None and merged_leftovers(w):
        n = w.would_lose
        return {"state": "discard",
                "reason": f"PR #{w.pr.number} merged; {n} uncommitted change{'s' if n != 1 else ''} "
                          f"would be saved, then the worktree removed"}
    if blocker:
        return {"state": "blocked", "reason": blocker[0]}
    if not w.ignored_scanned:
        return {"state": "check", "reason": "Local files need checking before removal"}
    return {"state": "ready", "reason": "Protected and small unclassified files will be archived first"}


def cmd_reap(wts: List[Worktree], args) -> int:
    return with_plan_json("reap", args, lambda plan: _reap(wts, args, plan))


def _reap(wts: List[Worktree], args, plan: dict) -> int:
    wts = only(wts, args)
    # Whether the caller named these worktrees. When they did, every refusal
    # is worth a sentence: they pointed at one thing and asked, and "nothing
    # to reap" as the only answer reads as the tool having done nothing.
    named = bool(getattr(args, "path", None))
    cands, skipped = [], []
    discard = bool(getattr(args, "discard_precious", False))
    discard_unknown = bool(getattr(args, "discard_unknown", False))
    discard_changes = bool(getattr(args, "discard_changes", False))
    discard_work = bool(getattr(args, "discard_work", False))
    folders = bool(getattr(args, "folders", False)) or discard_work
    drop_branch = bool(getattr(args, "delete_branch", False)) \
        or bool(load_config().get("delete_finished_branch"))
    if folders and not named:
        # Measured: with no --path, --discard-work matched all 31 worktrees
        # on one machine, open PRs included, and --folders 15. Both widen what
        # a sweep reaches, so like `push` they act only on folders you name.
        die("--folders and --discard-work need --path: they reach unfinished work, "
            "so they are never a sweep.\n"
            "       `ws --json` lists every worktree and its path.")
    begin_step()
    for i, w in enumerate(wts):
        progress(i, len(wts), f"checking safety of {w.repo}/{w.name}")
        blocker = reap_blocker(w, force=args.force, discard_unknown=discard_unknown, inspect=True,
                               discard_changes=discard_changes, folders=folders,
                               discard_work=discard_work)
        if blocker:
            if named or finished(w):
                skipped.append((w, blocker[0], blocker[1]))
            continue
        cands.append(w)
    progress(len(wts), len(wts), "safety checks complete")

    for w, why, flag in skipped:
        over = f" — {flag} overrides" if flag else ""
        print(f"{C.yellow}skip{C.off} {w.repo}/{w.name} {C.dim}({why}{over}){C.off}")
    plan["skipped"] = [{"path": w.path, "repo": w.repo, "name": w.name, "why": why,
                        "override": flag} for w, why, flag in skipped]
    plan["paths"] = [w.path for w in cands]
    # The uncommitted edits each removal would discard, saved first. Named in
    # the plan's hash, so an edit made after the preview is a different plan.
    changes = {w.path: changed_files(w) for w in cands
               if (discard_changes or discard_work) and not args.force and w.would_lose > 0}
    if any(v is None for v in changes.values()):
        bad = [p for p, v in changes.items() if v is None]
        cands = [w for w in cands if w.path not in bad]
        plan["paths"] = [w.path for w in cands]
        for p in bad:
            print(f"{C.yellow}skip{C.off} {p} {C.dim}(could not list its uncommitted changes){C.off}")
            plan["skipped"].append({"path": p, "repo": "", "name": os.path.basename(p),
                                    "why": "could not list its uncommitted changes", "override": ""})
            changes.pop(p)
    plan["changes"] = changes
    # Commits on no remote, and where each set ends up: a branch keeps its
    # own (reporting only the viewer's unpushed commits, never a colleague's),
    # and a detached HEAD's are bundled, since nothing else points at them
    # (unless it is a colleague's open PR checkout, whose commits live on GitHub).
    bundled = {w.path for w in cands
               if discard_work and not args.force and not w.branch
               and w.unpushed > 0 and not w.landed and not is_review_checkout(w)}
    plan["commits"] = {
        w.path: (f"{w.unpushed} commit{'s' if w.unpushed != 1 else ''} saved on a rescue branch"
                 if w.path in bundled else
                 f"{w.unpushed_mine} commit{'s stay' if w.unpushed_mine != 1 else ' stays'} on branch {w.branch}")
        for w in cands if discard_work and w.unpushed > 0 and not w.landed
        and (w.path in bundled or (w.branch and w.unpushed_mine > 0))}
    # Unrecognised files too large to set aside go with a folder you are done
    # with, and are named here because they do not come back.
    dropped = {w.path for w in cands if discard_work and not discard_unknown and w.unknown_paths
               and (w.unknown_kb < 0 or w.unknown_kb > KEEP_UNKNOWN_KB)}
    plan["dropped_unknown"] = {w.path: list(w.unknown_paths) for w in cands if w.path in dropped}
    plan["changes_kept_in"] = str(kept_root()) if changes or bundled else ""
    # Branches that go with their folders, and protected files that are the
    # main checkout's own and so need no copy. Both are in the hash: a plan
    # that kept a branch must not approve a run that deletes it.
    heads = {w.path: git(["rev-parse", "HEAD"], cwd=w.path)[1].strip() for w in cands}
    branches = {w.path: w.branch for w in cands if drop_branch and branch_is_done(w)}
    plan["branches"] = branches
    going = [w.path for w in cands]
    _checkout_cache.clear()
    duplicates = {w.path: ([e for e in w.precious_hits
                            if not discard and copy_elsewhere(w, e, going)]
                           + [e for e in w.unknown_paths if not discard_unknown and w.path not in dropped
                              and copy_elsewhere(w, e, going)])
                  for w in cands if (not discard and w.precious_hits) or (not discard_unknown and w.unknown_paths)}
    duplicates = {p: sorted(set(es)) for p, es in duplicates.items() if es}
    plan["duplicates"] = duplicates
    # An override approves the ignored files too. If one appears after the
    # preview, the same worktree path must no longer authorise its removal.
    # Keeping and discarding are different plans over the same set, so the
    # hash says which: a preview that set files aside must not approve a run
    # that deletes them.
    plan["plan"] = plan_hash("reap", [
        f"{w.path}\t{heads.get(w.path, '')}\t{'force' if args.force else ''}"
        f"\t{','.join(sorted(w.precious_hits))}\t{','.join(sorted(w.unknown_paths))}"
        f"\t{'discard' if discard else 'keep'}\t{'discard' if discard_unknown else 'keep'}"
        f"\t{','.join(changes.get(w.path, []))}\t{'folder' if folders else 'finished'}"
        f"\t{'anyway' if discard_work else ''}\t{plan['commits'].get(w.path, '')}"
        f"\t{branches.get(w.path, '')}\t{','.join(duplicates.get(w.path, []))}"
        for w in cands])
    plan["precious"] = {
        w.path: rest for w in cands
        if (rest := [e for e in w.precious_hits if e not in set(duplicates.get(w.path, ()))])
    }
    plan["unknown"] = {
        w.path: rest for w in cands
        if w.path not in dropped
        and (rest := [e for e in w.unknown_paths if e not in set(duplicates.get(w.path, ()))])
    }
    plan["keeps_unknown"] = bool(plan["unknown"]) and not discard_unknown
    # Where the precious files go; empty when they are discarded instead.
    plan["kept_in"] = str(kept_root()) if plan["precious"] and not discard else ""
    plan["count"] = len(cands)
    plan["kb"] = sum(w.size_kb for w in cands if w.size_kb > 0)
    if plan_mismatch("reap", args, plan["plan"]):
        return 3
    if not cands:
        print(f"{C.dim}nothing to reap.{C.off}")
        return 0

    total = plan["kb"]
    for w in cands:
        print(f"  {C.dim}{w.repo:<16}{C.off} {w.name:<40} "
              f"{COLOR.get(w.status,'')}{w.status}{C.off} {C.dim}{human(w.size_kb)}{C.off}")
        if w.deleted:
            # Said, because "--force" is about to be passed for it.
            print(f"           {C.dim}{w.deleted} deleted tracked file"
                  f"{'s' if w.deleted != 1 else ''} — git still has "
                  f"{'them' if w.deleted != 1 else 'it'}, nothing to lose{C.off}")
        precious, unknown = ignored_by_kind(w)
        if w.path in branches:
            print(f"           {C.cyan}branch{C.off} {C.dim}{branches[w.path]} is finished and goes too{C.off}")
        same = duplicates.get(w.path, [])
        if same:
            shown = ", ".join(same[:3]) + ("…" if len(same) > 3 else "")
            print(f"           {C.dim}{shown} — already in another checkout of this repo, nothing to save{C.off}")
            precious = [e for e in precious if e not in same]
            unknown = [e for e in unknown if e not in same]
        if precious and discard:
            # Said once more, right above the number, because this is the line
            # that is about to go.
            print(f"           {C.red}discarding{C.off} {C.dim}{', '.join(precious[:5])}{C.off}")
        elif precious:
            shown = ", ".join(precious[:3]) + ("…" if len(precious) > 3 else "")
            print(f"           {C.cyan}keeping{C.off} {C.dim}{shown} — set aside first{C.off}")
        if changes.get(w.path):
            files = changes[w.path]
            shown = ", ".join(files[:4]) + ("…" if len(files) > 4 else "")
            print(f"           {C.cyan}saving{C.off} {len(files)} uncommitted change"
                  f"{'s' if len(files) != 1 else ''} before discarding: {C.dim}{shown}{C.off}")
        if plan["commits"].get(w.path):
            print(f"           {C.cyan}{plan['commits'][w.path]}{C.off}")
        if unknown and w.path in dropped:
            shown = ", ".join(unknown[:4]) + ("…" if len(unknown) > 4 else "")
            print(f"           {C.red}deleting{C.off} {len(unknown)} unclassified ignored path"
                  f"{'s' if len(unknown) != 1 else ''}, too large to set aside: {C.dim}{shown}{C.off}")
            unknown = []
        if unknown:
            shown = ", ".join(unknown[:4]) + ("…" if len(unknown) > 4 else "")
            verb = f"{C.yellow}discarding{C.off}" if discard_unknown else f"{C.cyan}keeping{C.off}"
            print(f"           {verb} {len(unknown)} unclassified ignored path"
                  f"{'s' if len(unknown) != 1 else ''} not recognised as build output: {shown}{C.off}")
    print(f"\n{len(cands)} worktrees" + (f", {human(total)}" if total > 0 else ""))
    if plan["kept_in"] or plan["keeps_unknown"]:
        print(f"{C.dim}files git cannot give back are copied to {kept_root()} "
              f"first — --discard-precious and --discard-unknown delete them instead{C.off}")

    if not args.yes:
        print(f"{C.dim}dry run — add --yes to remove them{C.off}")
        return 0

    begin_step()
    removed, failed, freed = 0, 0, 0
    completed = []
    # Rescue branches whose record was removed or expired go first: the kept
    # folder is where a rescue is listed, so one without a record is unseen.
    swept: set = set()
    drop_empty_kept()
    for w in cands:
        cd0 = common_dir(w.path) or ""
        if cd0 and cd0 not in swept:
            swept.add(cd0)
            sweep_rescues(cd0, w.repo)
    for i, w in enumerate(cands):
        progress(i, len(cands), f"removing {w.repo}/{w.name}")
        same = set(duplicates.get(w.path, []))
        keep = (([] if discard else [e for e in w.precious_hits if e not in same])
                + ([] if discard_unknown or w.path in dropped
                   else [e for e in w.unknown_paths if e not in same]))
        archived_kb = 0
        dest = kept_dest(w)
        if changes.get(w.path) or w.path in bundled or w.path in plan["commits"]:
            progress(i, len(cands), f"saving changes in {w.repo}/{w.name}")
            saved, err = save_changes(w, changes.get(w.path, []), bundle=w.path in bundled,
                                      dest=dest)
            if saved is None:
                failed += 1
                print(f"{C.red}failed{C.off}  {w.repo}/{w.name} "
                      f"{C.dim}could not save its changes, so it was left: {err[:90]}{C.off}")
                continue
            archived_kb += max(du_kb(str(saved), cache=False), 0)
            print(f"{C.cyan}saved{C.off}   {w.repo}/{w.name} {C.dim}on a rescue branch; how to restore is in {saved}{C.off}")
            progress(i, len(cands), f"removing {w.repo}/{w.name}")
        if keep:
            kept, err = keep_precious(w, keep, on_progress=lambda n, total: progress(
                i, len(cands), f"preserving {w.repo}/{w.name}: {n} of {total} paths"), dest=dest)
            if kept is None:
                # Not one file is worth guessing about: the worktree stays.
                failed += 1
                print(f"{C.red}failed{C.off}  {w.repo}/{w.name} "
                      f"{C.dim}could not set its files aside, so it was left: {err[:90]}{C.off}")
                continue
            archived_kb = max(du_kb(str(kept), cache=False), 0)
            progress(i, len(cands), f"removing {w.repo}/{w.name}")
            print(f"{C.cyan}kept{C.off}    {w.repo}/{w.name} {C.dim}{len(keep)} "
                  f"path{'s' if len(keep) != 1 else ''} in {kept}{C.off}")
        cd = common_dir(w.path) or ""
        # Git refuses a worktree with deleted tracked files without --force,
        # though every one of them is still in git. Only when nothing else is
        # uncommitted, and ignored files were already set aside above.
        forced = (args.force or (w.deleted > 0 and w.would_lose == 0)
                  or bool(changes.get(w.path)) or w.path in bundled)
        cmd = ["worktree", "remove", w.path] + (["--force"] if forced else [])
        rc, _, err = git(cmd, gitdir=cd or None, cwd=None if cd else w.path)
        # Git's word is about its registration, not the disk: it unregisters a
        # worktree whose files it could not all delete, and a process still in
        # the folder can write build output back after a clean delete. Either
        # way the folder is checked, and rebuildable leftovers finished off.
        left: List[str] = []
        if cd and (rc == 0 or not still_registered(cd, w.path)):
            gone, left = finish_removal(w.path)
            if rc != 0 and gone:
                rc = 0
            if left:
                plan.setdefault("residue", {})[w.path] = left
                shown = ", ".join(left[:4]) + ("…" if len(left) > 4 else "")
                print(f"{C.yellow}left{C.off}    {w.repo}/{w.name} {C.dim}git let it go, but these "
                      f"stayed in the folder: {shown}{C.off}")
        if rc == 0:
            removed += 1
            completed.append(w.path)
            freed += max(w.size_kb - archived_kb, 0)
            forget_size(w.path)
            print(f"{C.green}removed{C.off} {w.repo}/{w.name}")
            if w.path in branches and cd:
                # Verify the branch still points at the reviewed HEAD before
                # removing it so a concurrent commit on that ref is never lost.
                expected_oid = heads.get(w.path, "")
                if expected_oid:
                    brc, _, berr = git(["update-ref", "-d", f"refs/heads/{branches[w.path]}",
                                        expected_oid], gitdir=cd)
                else:
                    brc, _, berr = git(["branch", "-D", branches[w.path]], gitdir=cd)
                if brc == 0:
                    print(f"{C.green}removed{C.off} branch {branches[w.path]}")
                else:
                    print(f"{C.yellow}kept{C.off}    branch {branches[w.path]} {C.dim}{berr[:90]}{C.off}")
            if drop_empty_parent(w.path):
                print(f"{C.green}removed{C.off} {os.path.dirname(w.path)} {C.dim}(now empty){C.off}")
        else:
            failed += 1
            print(f"{C.red}failed{C.off}  {w.repo}/{w.name} {C.dim}{err[:90]}{C.off}")
    progress(len(cands), len(cands), "")
    save_size_cache()
    plan.update(done=True, removed=removed, failed=failed, freed_kb=freed, completed_paths=completed)
    print(f"\n{removed} removed" + (f", {failed} failed" if failed else "")
          + (f", {human(freed)} returned" if removed and total > 0 else ""))
    return 1 if failed else 0


def canonical(path: str) -> str:
    """A path as the filesystem spells it: links resolved, and on macOS's
    case-insensitive volumes the letters' case too.

    `realpath` keeps whatever case it was given. Git records a worktree under
    the spelling it was created with, so `~/Dev/x` and `~/dev/x` are one
    folder that string comparison sees as two: measured, a worktree made from
    a `Dev` shell was missing from every comparison against the `dev` root.
    For a path that does not exist, the deepest existing parent is spelled
    as the disk spells it and the rest is kept.
    """
    real = os.path.realpath(os.path.expanduser(path))
    if sys.platform != "darwin":
        return real
    import fcntl
    head, tail = real, ""
    while head and head != os.sep:
        try:
            fd = os.open(head, os.O_RDONLY | getattr(os, "O_SYMLINK", 0) | os.O_NONBLOCK)
        except OSError:
            head, rest = os.path.split(head)
            tail = os.path.join(rest, tail) if tail else rest
            continue
        try:
            spelled = fcntl.fcntl(fd, 50, b"\0" * 1024)      # F_GETPATH
            head = spelled.split(b"\0", 1)[0].decode("utf-8", "surrogateescape") or head
        except OSError:
            pass
        finally:
            os.close(fd)
        break
    return os.path.join(head, tail) if tail else head


def same_path(a: str, b: str) -> bool:
    return canonical(a) == canonical(b)


def still_registered(gitdir: str, path: str) -> bool:
    """Whether git still lists a worktree at `path`."""
    rc, out, _ = git(["worktree", "list", "--porcelain"], gitdir=gitdir)
    if rc != 0:
        return True          # cannot tell: say the cautious thing
    want = canonical(path)
    return any(canonical(l[9:]) == want for l in out.splitlines() if l.startswith("worktree "))


# Names nobody gives a folder of their own: output only a build or an
# installer makes. `dist`, `build`, `out`, `output`, `vendor` and `coverage`
# are absent on purpose; in a folder git never ignored, a person's
# `my-exports/output/` has exactly that shape.
UNMISTAKABLE_OUTPUT = {"node_modules", ".next", ".nuxt", ".turbo", ".svelte-kit", ".parcel-cache",
                       ".gradle", ".kotlin", "DerivedData", "__pycache__", ".pytest_cache",
                       ".mypy_cache", ".ruff_cache", ".dart_tool", ".angular", ".astro"}


def residue(path: str, limit: int = 200, strict: bool = False) -> Tuple[List[str], List[str]]:
    """What is left in a folder a removal did not finish, as (rebuildable,
    other): top-down, a known output folder or a generated file is
    rebuildable whole; anything else is named. `git worktree remove` deletes
    the registration even when it could not delete every file, and a dev
    server or watcher still running in the folder writes `.next/` or a cache
    back seconds after the delete: measured, two such shells of `.next/` and
    `node_modules/.cache` sat beside the live worktrees for months, on no
    list, because git no longer knew them and they were not checkouts."""
    rebuildable: List[str] = []
    other: List[str] = []

    def walk(rel: str) -> None:
        full = os.path.join(path, rel) if rel else path
        try:
            names = sorted(os.listdir(full))
        except OSError:
            other.append(rel or ".")
            return
        for name in names:
            r = os.path.join(rel, name) if rel else name
            if len(other) >= limit:
                return
            if name == ".DS_Store":
                rebuildable.append(r)
                continue
            kind = classify_ignored(r, path)
            full_r = os.path.join(path, r)
            if strict:
                # No git said any of this was ignored: only output that could
                # be nothing else, never a guess from a common word.
                sure = kind == SAFE and os.path.isdir(full_r) and not os.path.islink(full_r) and (
                    name in UNMISTAKABLE_OUTPUT or cache_tagged(full_r))
                if sure:
                    rebuildable.append(r)
                    continue
            elif kind in (SAFE, GENERATED):
                rebuildable.append(r)
                continue
            if os.path.isdir(os.path.join(path, r)) and not os.path.islink(os.path.join(path, r)):
                walk(r)
            else:
                other.append(r)
    walk("")
    return rebuildable, other


def finish_removal(path: str, attempts: int = 3, strict: bool = False) -> Tuple[bool, List[str]]:
    """Make sure a removed worktree's folder is really gone.

    Called once git no longer lists the worktree. Rebuildable leftovers are
    deleted, a few times over if something keeps writing them back; anything
    else stays, and is returned by name. (gone, what is left)."""
    for attempt in range(attempts):
        if not os.path.lexists(path):
            return True, []
        if os.path.islink(path):
            return False, ["."]
        rebuildable, other = residue(path, strict=strict)
        if other:
            return False, other
        for rel in sorted(rebuildable, key=lambda r: -r.count(os.sep)):
            full = os.path.join(path, rel)
            if not inside(path, full):
                continue
            with contextlib.suppress(OSError):
                if os.path.isdir(full) and not os.path.islink(full):
                    shutil.rmtree(full)
                else:
                    os.unlink(full)
        # Empty folders the walk passed through on the way down.
        for parent, dirs, files in os.walk(path, topdown=False):
            for d in dirs:
                with contextlib.suppress(OSError):
                    os.rmdir(os.path.join(parent, d))
        with contextlib.suppress(OSError):
            os.rmdir(path)
        if not os.path.lexists(path):
            return True, []
        time.sleep(0.2 * (attempt + 1))
    _, other = residue(path, strict=strict)
    return not os.path.lexists(path), other or ["(rewritten while being deleted)"]


def drop_empty_parent(path: str) -> bool:
    """Remove the folder a worktree sat in, once the worktree was its last
    occupant. One level only, nothing but Finder's `.DS_Store` may be in it,
    and never a home, a filesystem root, a configured scan root, or a folder
    that holds a repo."""
    parent = os.path.dirname(os.path.abspath(path))
    home = canonical("~")
    if parent in ("/", os.path.expanduser("~")) or parent.count(os.sep) < 3:
        return False
    try:
        real_parent = canonical(parent)
        roots = {canonical(r) for r in (load_config().get("roots") or []) if r}
        if real_parent in roots or real_parent == home or os.path.exists(os.path.join(parent, ".git")):
            return False
        if not only_finder_litter(parent):
            return False
        if ".DS_Store" in os.listdir(parent):
            os.remove(os.path.join(parent, ".DS_Store"))
        os.rmdir(parent)
        return True
    except OSError:
        return False


def inside(root: str, candidate: str) -> bool:
    """True only if `candidate` really lives under `root`.

    Delete paths are built from git output, so they should always be relative and
    contained. "Should" is not a property you rely on in code that removes files.
    """
    try:
        r = os.path.realpath(root)
        c = os.path.realpath(candidate)
    except OSError:
        return False
    return c != r and (c + os.sep).startswith(r + os.sep)


def cmd_clean(wts: List[Worktree], args) -> int:
    return with_plan_json("clean", args, lambda plan: _clean(wts, args, plan))


def _clean(wts: List[Worktree], args, plan: dict) -> int:
    if args.list_unknown:
        incomplete = [w for w in wts if w.uncertain]
        if incomplete:
            for w in incomplete: print(f"cannot classify {w.repo}/{w.name}: {w.uncertain}")
            return 1
        seen = sorted({p for w in wts for p in w.unknown_paths})
        if not seen:
            print(f"{C.dim}every ignored path was recognised.{C.off}")
            return 0
        print(f"{C.dim}ignored, but not recognised as regenerable or precious.\n"
              f"left alone. add to 'regenerable' or 'precious' in "
              f"{config_path()} to classify.{C.off}\n")
        for p in seen:
            print(f"  {p}")
        return 0

    wts = only(wts, args)
    targets = []
    skipped = []
    for w in wts:
        if w.uncertain:
            skipped.append({"path": w.path, "repo": w.repo, "name": w.name,
                            "why": w.uncertain, "override": ""})
            print(f"skip {w.repo}/{w.name} ({w.uncertain})")
            continue
        if args.stale and w.status not in (STALE, MERGED, EMPTY):
            continue
        if w.reclaim_kb > 0 and w.reclaim_paths:
            targets.append(w)
    targets.sort(key=lambda w: -w.reclaim_kb)
    plan["skipped"] = skipped
    plan["paths"] = [w.path for w in targets]
    plan["plan"] = plan_hash("clean", [f"{w.path}\t{rel}" for w in targets
                                       for rel in w.reclaim_paths])
    plan["entries"] = {w.path: list(w.reclaim_paths) for w in targets}
    plan["precious"] = {w.path: list(w.precious_hits) for w in targets if w.precious_hits}
    plan["count"] = len(targets)
    plan["kb"] = sum(w.reclaim_kb for w in targets)

    if plan_mismatch("clean", args, plan["plan"]):
        return 3
    if not targets:
        print(f"{C.dim}nothing reclaimable under that filter.{C.off}")
        return 0

    total = plan["kb"]
    for w in targets:
        print(f"  {C.green}{human(w.reclaim_kb):>7}{C.off}  {C.dim}{w.repo:<14}{C.off} "
              f"{w.name:<38} {COLOR.get(w.status,'')}{w.status}{C.off}")
        if args.verbose:
            for p in w.reclaim_paths:
                print(f"           {C.dim}{p}{C.off}")
        if w.precious_hits:
            print(f"           {C.yellow}keeping{C.off} {C.dim}"
                  f"{', '.join(w.precious_hits[:5])}{C.off}")

    print(f"\n{C.green}{human(total)}{C.off} reclaimable from {len(targets)} worktrees")
    protected = sorted({p for w in targets for p in w.precious_hits})
    if protected:
        print(f"{C.dim}never touched: {', '.join(protected[:6])}"
              f"{'…' if len(protected) > 6 else ''}{C.off}")

    if not args.yes:
        print(f"{C.dim}dry run — add --yes to delete. "
              f"everything listed is reproducible by a build or install.{C.off}")
        return 0

    begin_step()
    freed, failed = 0, 0
    completed = []
    for i, w in enumerate(targets):
        row_failed = False
        progress(i, len(targets), f"cleaning {w.repo}/{w.name}")
        for rel in w.reclaim_paths:
            full = os.path.join(w.path, rel)
            if classify_ignored(rel, w.path) != SAFE:      # belt and braces
                failed += 1
                row_failed = True
                print(f"failed {w.repo}/{w.name}: {rel} is no longer safe build output")
                continue
            if not inside(w.path, full):
                print(f"failed {w.repo}/{w.name}: {full} is outside the worktree")
                failed += 1
                row_failed = True
                continue
            if not os.path.lexists(full):
                continue
            kb = du_kb(full, timeout=60)
            if classify_ignored(rel, w.path) != SAFE:      # re-verify after du
                failed += 1
                row_failed = True
                print(f"failed {w.repo}/{w.name}: {rel} is no longer safe build output")
                continue
            try:
                if os.path.isdir(full) and not os.path.islink(full):
                    shutil.rmtree(full)
                else:
                    os.remove(full)
                freed += max(kb, 0)
                forget_size(full)
                forget_size(w.path)
            except OSError as e:
                failed += 1
                row_failed = True
                print(f"failed {w.repo}/{w.name}: could not remove {rel}: {e}")
        if not row_failed:
            completed.append(w.path)
            print(f"{C.green}cleaned{C.off} {w.repo}/{w.name}")
    progress(len(targets), len(targets), "")
    save_size_cache()
    plan.update(done=True, freed_kb=freed, failed=failed, completed_paths=completed)
    print(f"\n{C.bold}{human(freed)}{C.off} returned"
          + (f", {failed} failures" if failed else ""))
    return 1 if failed else 0


def worktree_remote(path: str, branch: Optional[str]) -> Optional[str]:
    """Where this branch would push to, asked rather than assumed.

    `origin` is the usual answer and not the only one: a fork checkout often
    pushes to `fork`, and guessing sends someone's work to the repo they were
    careful not to write to.
    """
    if not branch:
        return None
    rc, out, _ = git(["config", "--get", f"branch.{branch}.pushRemote"], cwd=path)
    if rc == 0 and out.strip():
        return out.strip()
    rc, out, _ = git(["config", "--get", "remote.pushDefault"], cwd=path)
    if rc == 0 and out.strip():
        return out.strip()
    rc, out, _ = git(["config", "--get", f"branch.{branch}.remote"], cwd=path)
    if rc == 0 and out.strip():
        return out.strip()
    rc, out, _ = git(["remote"], cwd=path)
    remotes = out.split() if rc == 0 else []
    return "origin" if "origin" in remotes else (remotes[0] if remotes else None)


def cmd_push(wts: List[Worktree], args) -> int:
    return with_plan_json("push", args, lambda plan: _push(wts, args, plan))


def _push(wts: List[Worktree], args, plan: dict) -> int:
    """Send commits that exist only on this machine to their remote.

    The one verb here that *creates* rather than removes, and the answer to a
    question the tool had been raising and dropping: it counted the commits
    that exist nowhere else, put the number on a card headed AT RISK, and
    offered nothing but two ways to delete things.

    It writes to a remote, which nothing else here does, so it is scoped hard:
    named worktrees only, never a sweep, and the plan hash is checked like any
    other. Nothing is rewritten, nothing is forced, and a branch with no
    remote is refused rather than guessed at.
    """
    wts = only(wts, args)
    if not getattr(args, "path", None):
        die("push needs --path: it writes to a remote, so it is never a sweep.\n"
            "       `ws --json` lists every worktree and its path.")
    cands, skipped = [], []
    for w in wts:
        if not w.branch:
            skipped.append((w, "detached HEAD — no branch to push", ""))
            continue
        if w.unpushed <= 0:
            skipped.append((w, "every commit here is already on a remote", ""))
            continue
        remote = worktree_remote(w.path, w.branch)
        if not remote:
            skipped.append((w, "no remote configured", ""))
            continue
        cands.append((w, remote, git(["rev-parse", "HEAD"], cwd=w.path)[1].strip()))

    for w, why, flag in skipped:
        print(f"{C.yellow}skip{C.off} {w.repo}/{w.name} {C.dim}({why}){C.off}")
    plan["skipped"] = [{"path": w.path, "repo": w.repo, "name": w.name, "why": why,
                        "override": flag} for w, why, flag in skipped]
    plan["paths"] = [w.path for w, _, _ in cands]
    # The commit, not the count. Amending leaves the count at one and changes
    # everything about what would be sent, so a hash over `unpushed` would
    # approve a preview of the commit you replaced.
    plan["plan"] = plan_hash("push", [f"{w.path}\t{r}\t{head}" for w, r, head in cands])
    plan["count"] = len(cands)
    plan["commits"] = sum(w.unpushed for w, _, _ in cands)
    # Said as data too, because the app draws it and the sentence below is the
    # only place a terminal reader sees it.
    plan["still_local"] = {w.path: w.dirty for w, _, _ in cands if w.dirty}

    if plan_mismatch("push", args, plan["plan"]):
        return 3
    if not cands:
        print(f"{C.dim}nothing to push.{C.off}")
        return 0

    for w, remote, _ in cands:
        print(f"  {C.dim}{w.repo:<16}{C.off} {w.name:<38} "
              f"{C.green}{w.unpushed} commit{'s' if w.unpushed != 1 else ''}{C.off} "
              f"{C.dim}-> {remote}{C.off}")
        for subject in w.solo_log[:5]:
            print(f"           {C.dim}{subject}{C.off}")
        if w.unpushed > len(w.solo_log):
            print(f"           {C.dim}…and {w.unpushed - len(w.solo_log)} more{C.off}")
        if w.dirty:
            # The honest half. A person reading "pushed" takes it to mean
            # "safe", and uncommitted files are exactly what it does not
            # cover - they are also the larger half of what is at stake here.
            print(f"           {C.yellow}{w.dirty} uncommitted file"
                  f"{'s' if w.dirty != 1 else ''} stay on this machine{C.off}")

    print(f"\n{plan['commits']} commit{'s' if plan['commits'] != 1 else ''} from {len(cands)} "
          f"branch{'es' if len(cands) != 1 else ''}")
    if not args.yes:
        print(f"{C.dim}dry run — add --yes to push. nothing is forced, and "
              f"nothing already on a remote is rewritten.{C.off}")
        return 0

    begin_step()
    pushed, failed = 0, 0
    for i, (w, remote, head) in enumerate(cands):
        progress(i, len(cands), f"pushing {w.repo}/{w.name}")
        refspec = f"{head}:refs/heads/{w.branch}" if head else w.branch
        rc, _, err = git(["push", "--set-upstream", remote, refspec],
                         cwd=w.path, timeout=180)
        if rc == 0:
            pushed += 1
            print(f"{C.green}pushed{C.off}  {w.repo}/{w.name} {C.dim}-> {remote}{C.off}")
        else:
            failed += 1
            print(f"{C.red}failed{C.off}  {w.repo}/{w.name} {C.dim}{err.strip()[:110]}{C.off}")
    progress(len(cands), len(cands), "")
    plan.update(done=True, pushed=pushed, failed=failed)
    print(f"\n{pushed} pushed" + (f", {failed} failed" if failed else ""))
    return 1 if failed else 0


def _locks(gitdir: str) -> Dict[str, str]:
    rc, out, _ = git(["worktree", "list", "--porcelain"], gitdir=gitdir)
    found: Dict[str, str] = {}
    for block in (out.strip().split("\n\n") if rc == 0 else []):
        lines = block.splitlines()
        path = next((l[9:] for l in lines if l.startswith("worktree ")), "")
        reason = next((l[6:].strip() or "locked" for l in lines
                       if l == "locked" or l.startswith("locked ")), "")
        if path and reason:
            found[os.path.realpath(path)] = reason
    return found


def cmd_unlock(args) -> int:
    """Release a lock, but not one a running process still holds."""
    failed = 0
    for p in args.path:
        path = os.path.realpath(os.path.expanduser(p))
        cd = common_dir(path)
        if not cd:
            print(f"{C.red}failed{C.off}  {p} {C.dim}(not inside a git repository){C.off}")
            failed += 1
            continue
        reason = _locks(cd).get(path, "")
        if not reason:
            print(f"{C.dim}{p} is not locked.{C.off}")
            continue
        probe = Worktree(repo="", path=path, branch=None, primary=False, base="", base_source="",
                         locked=reason, origin=folder_origin(path))
        info = lock_info(probe) or {}
        if (info.get("pid") or info.get("agent")) and not info.get("stale") and not args.force:
            who = f"process {info['pid']} is still running" if info.get("pid") else "an agent session holds this lock"
            print(f"{C.yellow}skip{C.off} {p} {C.dim}({who} — "
                  f"--force overrides){C.off}")
            failed += 1
            continue
        rc, _, err = git(["worktree", "unlock", path], gitdir=cd)
        if rc == 0:
            print(f"{C.green}unlocked{C.off} {p}")
        else:
            failed += 1
            print(f"{C.red}failed{C.off}  {p} {C.dim}{err[:90]}{C.off}")
    return 1 if failed else 0


def remove_residue(folder: str, yes: bool) -> Tuple[bool, str]:
    """Delete a `residue` leftover: a folder that is no checkout and holds
    only rebuildable output. Everything is re-checked here, at the moment of
    deleting, not taken from the scan that listed it. (ok, message)."""
    full = os.path.abspath(os.path.expanduser(folder))
    c = canonical(full)
    roots = {canonical(r) for r in (load_config().get("roots") or []) if r}
    if not os.path.isdir(full) or os.path.islink(full):
        return False, "not a folder"
    if c in roots or c == canonical("~") or full.count(os.sep) < 3:
        return False, "a scan root or a home folder is never removed"
    if os.path.lexists(os.path.join(full, ".git")):
        return False, "it is a checkout; use reap"
    if path_in_use(full):
        return False, "a process is working in it; stop it first, or it writes the output back"
    rebuildable, other = residue(full, strict=True)
    if other:
        shown = ", ".join(other[:4]) + ("…" if len(other) > 4 else "")
        return False, f"it holds more than rebuildable output: {shown}"
    if not yes:
        return True, f"would delete {full} ({', '.join(rebuildable[:4])}{'…' if len(rebuildable) > 4 else ''})"
    gone, left = finish_removal(full, strict=True)
    forget_size(full)
    if not gone:
        return False, "could not delete all of it: " + ", ".join(left[:4])
    return True, f"removed {full}"


def cmd_prune(args) -> int:
    """`git worktree prune`, previewed first like every other change here."""
    failed = 0
    seen: List[str] = []
    for folder in getattr(args, "residue", None) or []:
        ok, message = remove_residue(folder, args.yes)
        print((f"{C.green}ok{C.off}      " if ok else f"{C.red}refused{C.off} ") + message)
        failed += 0 if ok else 1
    for p in args.path or []:
        cd = common_dir(os.path.expanduser(p))
        if not cd:
            print(f"{C.red}failed{C.off}  {p} {C.dim}(not inside a git repository){C.off}")
            failed += 1
            continue
        if cd in seen:
            continue
        seen.append(cd)
        cmd = ["worktree", "prune", "-v"] + ([] if args.yes else ["--dry-run"])
        rc, out, err = git(cmd, gitdir=cd)
        text = (out + "\n" + err).strip()
        if rc != 0:
            failed += 1
            print(f"{C.red}failed{C.off}  {p} {C.dim}{err[:90]}{C.off}")
        elif not text:
            print(f"{C.dim}{Path(cd).parent.name}: nothing to prune.{C.off}")
        else:
            print(text)
    if not args.yes and not failed:
        print(f"{C.dim}dry run — add --yes to prune{C.off}")
    return 1 if failed else 0


# ─────────────────────────────────────────────────────────────────────────────
# Running: what is listening, and for which worktree
#
# "Which of my dev servers is on :3000, and is it the one in this folder?" is
# asked with `lsof` and answered with `kill` several times a day. Everything
# here reads three tables (who listens, who sits where, who started whom) and
# never calls `gather()`: the answer has to arrive in well under a second, and
# it must not wait behind a census of every repo.
#
# A process id is not an identity. The kernel reuses them, so the only thing
# `stop` will signal is a pid whose command and start time still match what
# the caller was shown, and whose working directory is inside a worktree.
# ─────────────────────────────────────────────────────────────────────────────

ENV_FILES = (".env", ".env.local")
ENV_PREFIX = ".env.development"
ENV_TEMPLATES = (".example", ".sample", ".template", ".dist")
ENV_PARENTS = ("apps", "packages")

# What may be stopped along with a listener: the things that start dev servers
# and restart them when they die. An interactive shell, an editor or a coding
# agent sitting in the same folder is none of these, and is never signalled.
RUNNERS = {"node", "npm", "pnpm", "yarn", "bun", "bunx", "npx", "deno", "turbo",
           "nx", "make", "just", "cargo", "uv", "poetry", "ruby", "bundle",
           "foreman", "overmind", "go", "air", "watchexec", "nodemon", "tsx"}
SHELLS = {"sh", "bash", "zsh", "dash", "fish"}
# A coding agent listens on a port too. It is shown, because it is there, and
# never offered a Stop: ending it mid-session is not "stopping a dev server".
SESSIONS = {"claude", "codex"}
AGENT_ARGS_RE = re.compile(
    r"(^|[\s/])(@anthropic-ai/claude-code|@openai/codex|claude-code|claude|codex)(\.js|\.mjs|\.cjs)?([\s/]|$)",
    re.I,
)
STOP_WAIT = 3.0


@dataclass
class Proc:
    pid: int
    ppid: int
    state: str
    started: str        # `ps -o lstart`, whitespace-normalised: half of an identity
    command: str


def parse_listeners(out: str) -> Dict[int, List[int]]:
    """`lsof -iTCP -sTCP:LISTEN -Fpn` -> {pid: [ports]}."""
    found: Dict[int, List[int]] = {}
    pid: Optional[int] = None
    for line in out.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            port = line.rsplit(":", 1)[-1]
            if port.isdigit() and int(port) not in found.setdefault(pid, []):
                found[pid].append(int(port))
    return {p: sorted(v) for p, v in found.items() if v}


def parse_cwds(out: str) -> Dict[int, str]:
    """`lsof -a -d cwd -Fpn` -> {pid: working directory}."""
    found: Dict[int, str] = {}
    pid: Optional[int] = None
    for line in out.splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n/") and pid is not None:
            found[pid] = line[1:]
    return found


def parse_ps(out: str) -> Dict[int, Proc]:
    """`ps -o pid=,ppid=,stat=,lstart=,comm=` -> {pid: Proc}."""
    found: Dict[int, Proc] = {}
    for line in out.splitlines():
        f = line.split(None, 8)
        if len(f) < 9 or not f[0].isdigit() or not f[1].isdigit():
            continue
        comm = f[8].strip()
        name = os.path.basename(comm) if comm.startswith("/") else comm
        found[int(f[0])] = Proc(int(f[0]), int(f[1]), f[2], " ".join(f[3:8]), name)
    return found


def process_table(pids: Optional[Sequence[int]] = None) -> Dict[int, Proc]:
    # LC_ALL=C: `lstart` is locale-formatted, and it is compared as a string.
    scope = ["-p", ",".join(str(p) for p in pids)] if pids else ["-ax"]
    _, out, _ = sh(["ps", *scope, "-o", "pid=,ppid=,stat=,lstart=,comm="],
                   timeout=8, env={"LC_ALL": "C"})
    return parse_ps(out)


def process_cwds(pids: Sequence[int]) -> Dict[int, str]:
    if not pids:
        return {}
    _, out, _ = sh(["lsof", "-a", "-d", "cwd", "-p", ",".join(str(p) for p in pids), "-Fpn"],
                   timeout=8)
    return parse_cwds(out)


def alive(p: Optional[Proc]) -> bool:
    return p is not None and not p.state.startswith("Z")


def runner_name(command: str) -> str:
    """`npm exec some-tool` and `-zsh` both name a program in their first word."""
    first = command.split(None, 1)[0] if command.strip() else ""
    return os.path.basename(first)


def process_args(pid: int) -> str:
    _, out, _ = sh(["ps", "-p", str(pid), "-o", "args="], timeout=4)
    return out


def is_agent_session(proc: Proc, args_line: Optional[str] = None) -> bool:
    """True when `proc` is a coding agent, including Node/Bun-hosted CLIs whose
    executable basename (`comm`) is `node` rather than `claude`/`codex`."""
    name = runner_name(proc.command)
    if name in SESSIONS:
        return True
    if name not in ("node", "bun", "deno") and not name.startswith("python"):
        return False
    line = process_args(proc.pid) if args_line is None else args_line
    return bool(line) and bool(AGENT_ARGS_RE.search(line))


def wraps_a_command(pid: int) -> bool:
    """A shell that exists to run one command line (`sh -c "next dev"`).

    The shell someone is typing into has no `-c`, and a login shell is spelled
    `-zsh`; neither is ever part of what `stop` signals.
    """
    out = process_args(pid)
    if not out:
        return False
    # Check flag tokens before the first non-flag argument so `zsh -l -c ...`
    # and paths containing spaces before flags are handled cleanly.
    for tok in out.split()[1:]:
        if tok == "--":
            return False
        if not tok.startswith("-"):
            continue
        if re.match(r"^-[a-zA-Z]*c$", tok):
            return True
    return False


def restart_chain(pid: int, table: Dict[int, Proc], cwds: Dict[int, str], root: str,
                  wraps=wraps_a_command, depth: int = 6,
                  is_agent=is_agent_session) -> List[Proc]:
    """The parents that would bring a stopped listener straight back.

    `pnpm dev` is a `node` that runs `sh -c` that runs the `node` holding the
    port; signal only the last and the first starts another. The walk goes up
    only while each parent is a known runner (or a one-command shell) whose
    own working directory is still inside the same worktree, so it stops at
    the terminal, the editor or the agent that launched the lot.
    """
    chain: List[Proc] = []
    cur = table.get(pid)
    while cur is not None and len(chain) < depth:
        parent = table.get(cur.ppid)
        if not alive(parent) or parent.pid <= 1:
            break
        where = cwds.get(parent.pid)
        if not where or not within(root, where):
            break
        if is_agent(parent):
            break
        name = runner_name(parent.command)
        if name.startswith("-"):
            break
        if name in SHELLS:
            if not wraps(parent.pid):
                break
        elif name not in RUNNERS and not name.startswith("python"):
            break
        chain.append(parent)
        cur = parent
    return chain


def within(root: str, candidate: str) -> bool:
    """Like `inside`, but the root itself counts: a server started at the top
    of a worktree is in that worktree."""
    r, c = os.path.realpath(root), os.path.realpath(candidate)
    return c == r or c.startswith(r + os.sep)


_toplevels: Dict[str, Optional[dict]] = {}


def worktree_of(cwd: str) -> Optional[dict]:
    """The deepest worktree containing `cwd`, by asking git from inside it."""
    if cwd in _toplevels:
        return _toplevels[cwd]
    found: Optional[dict] = None
    if os.path.isdir(cwd):
        rc, out, _ = git(["rev-parse", "--path-format=absolute", "--show-toplevel",
                          "--git-common-dir", "--abbrev-ref", "HEAD"], cwd=cwd, timeout=5)
        lines = out.splitlines()
        if rc != 0 and len(lines) >= 2:       # an unborn branch still has a toplevel
            lines = lines[:2] + ["HEAD"]
        if len(lines) >= 3 and lines[0]:
            top = os.path.realpath(lines[0])
            common = os.path.realpath(lines[1])
            found = {"path": top, "gitdir": common,
                     "branch": None if lines[2] == "HEAD" else lines[2],
                     "primary": os.path.isdir(os.path.join(top, ".git"))}
    _toplevels[cwd] = found
    return found


def known_gitdirs(cfg: dict, here: bool) -> Optional[set]:
    """The repos being watched, or None when every repo counts.

    With roots configured, a server only belongs to a worktree of a repo
    under them: the same list the rest of the app shows. With none (or
    `--here`) there is no list to be outside of.
    """
    roots = [] if here else (cfg.get("roots") or [])
    if not roots:
        if here:
            cd = common_dir(os.getcwd())
            return {os.path.realpath(cd).lower()} if cd else set()
        return None
    return {os.path.realpath(g).lower() for g in find_repos(roots)}


def env_names(folder: str) -> List[str]:
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return sorted(n for n in names
                  if (n in ENV_FILES or n.startswith(ENV_PREFIX))
                  and not n.endswith(ENV_TEMPLATES)
                  and os.path.isfile(os.path.join(folder, n)))


def env_presence(worktree: str, main: Optional[str]) -> List[dict]:
    """Which env files each app folder has. Names only: nothing is opened.

    A new worktree does not inherit ignored files, so "the server starts and
    every request fails" is very often a `.env.local` that exists in the main
    checkout and not here. That is the one thing reported as `missing`.
    """
    folders = [""]
    for parent in ENV_PARENTS:
        for base in ([worktree] + ([main] if main else [])):
            try:
                subs = sorted(os.listdir(os.path.join(base, parent)))
            except OSError:
                continue
            for s in subs:
                rel = os.path.join(parent, s)
                if rel not in folders and os.path.isfile(os.path.join(base, rel, "package.json")):
                    folders.append(rel)
    report: List[dict] = []
    for rel in folders:
        here = env_names(os.path.join(worktree, rel))
        there = env_names(os.path.join(main, rel)) if main else []
        missing = [n for n in there if n not in here]
        if here or missing:
            report.append({"folder": rel, "present": here, "missing": missing})
    return report


def behind_base(wt: dict, repo: str, cfg: dict) -> Tuple[Optional[int], str]:
    """Commits the base has that this worktree does not, as of the last fetch.

    Read without the forge, so a branch whose PR targets something other than
    the repo's usual base is measured against the usual one here. A client
    holding the full scan's figure should prefer it.
    """
    base, _ = resolve_base(wt["gitdir"], repo, wt["branch"], cfg, None)
    if not base:
        return None, ""
    rc, out, _ = git(["rev-list", "--count", f"HEAD..{base}"], cwd=wt["path"], timeout=5)
    return (int(out) if rc == 0 and out.isdigit() else None), base


def main_of(wt: dict) -> Optional[str]:
    if wt["primary"] or os.path.basename(wt["gitdir"]) != ".git":
        return None
    return os.path.dirname(wt["gitdir"])


def running(cfg: dict, here: bool = False) -> dict:
    if not have("lsof"):
        return {"version": VERSION, "worktrees": [], "other": [],
                "error": "lsof is not available, so listening ports cannot be read"}
    rc, out, err = sh(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fpn"], timeout=8)
    listeners = parse_listeners(out)
    # lsof exits 1 for "nothing matched" as well as for failure.
    if rc != 0 and not listeners and err and "timed out" in err:
        return {"version": VERSION, "worktrees": [], "other": [], "error": "lsof timed out"}
    table = process_table()
    wanted = set(listeners)
    for pid in listeners:                       # and whoever might restart them
        cur, hops = table.get(pid), 0
        while cur is not None and cur.ppid > 1 and hops < 6:
            wanted.add(cur.ppid)
            cur, hops = table.get(cur.ppid), hops + 1
    cwds = process_cwds(sorted(wanted))
    known = known_gitdirs(cfg, here)

    groups: Dict[str, dict] = {}
    other: List[dict] = []
    for pid in sorted(listeners):
        proc = table.get(pid)
        if not alive(proc):
            continue
        cwd = cwds.get(pid, "")
        wt = worktree_of(cwd) if cwd else None
        if wt and known is not None and wt["gitdir"].lower() not in known:
            wt = None
        row = {"pid": pid, "command": proc.command, "started": proc.started,
               "ports": listeners[pid], "cwd": cwd}
        if not wt:
            other.append(row)
            continue
        row["folder"] = os.path.relpath(os.path.realpath(cwd), wt["path"])
        if row["folder"] == ".":
            row["folder"] = ""
        row["stoppable"] = not is_agent_session(proc)
        row["also"] = [{"pid": p.pid, "command": p.command, "started": p.started}
                       for p in restart_chain(pid, table, cwds, wt["path"])]
        g = groups.get(wt["path"])
        if g is None:
            main = main_of(wt)
            repo = os.path.basename(os.path.dirname(wt["gitdir"])) \
                if os.path.basename(wt["gitdir"]) == ".git" else os.path.basename(wt["gitdir"])
            g = groups[wt["path"]] = {
                "path": wt["path"], "name": os.path.basename(wt["path"]), "repo": repo,
                "branch": wt["branch"], "primary": wt["primary"],
                "env": env_presence(wt["path"], main), "servers": []}
            g["behind"], g["base"] = behind_base(wt, repo, cfg)
        g["servers"].append(row)
    # Tasks (M4): a worktree with a task says so, and one whose tmux session
    # is alive is shown even with nothing listening -- its shell and windows
    # are running, and "Open terminal" is how to reach them.
    try:
        import wstask
        wstask.bind(sys.modules[__name__])
        tasks = wstask.running_tasks()
    except Exception:
        tasks = {}
    by_real = {os.path.realpath(p): p for p in groups}
    for real, task in tasks.items():
        if real in by_real:
            groups[by_real[real]]["task"] = task
            continue
        if not task.get("session_alive"):
            continue
        wt = worktree_of(real)
        if not wt or (known is not None and wt["gitdir"].lower() not in known):
            continue
        main = main_of(wt)
        repo = os.path.basename(os.path.dirname(wt["gitdir"])) \
            if os.path.basename(wt["gitdir"]) == ".git" else os.path.basename(wt["gitdir"])
        g = groups[wt["path"]] = {
            "path": wt["path"], "name": os.path.basename(wt["path"]), "repo": repo,
            "branch": wt["branch"], "primary": wt["primary"],
            "env": env_presence(wt["path"], main), "servers": [], "task": task}
        g["behind"], g["base"] = behind_base(wt, repo, cfg)
    for g in groups.values():
        g["servers"].sort(key=lambda r: r["ports"][0])
    other.sort(key=lambda r: r["ports"][0])
    return {"version": VERSION, "error": None, "other": other,
            "worktrees": sorted(groups.values(), key=lambda g: (g["repo"].lower(), g["name"].lower()))}


def cmd_ports(args, cfg: dict) -> int:
    report = running(cfg, here=args.here)
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    if report["error"]:
        print(f"{C.red}{report['error']}{C.off}")
        return 1
    if not report["worktrees"] and not report["other"]:
        print(f"{C.dim}Nothing is listening.{C.off}")
        return 0
    for g in report["worktrees"]:
        print(f"{C.bold}{g['repo']}/{g['name']}{C.off} {C.dim}{g['branch'] or 'detached'}{C.off}")
        t = g.get("task")
        if t:
            ses = ("session " + t["session"]) if t.get("session_alive") else "no session"
            print(f"  {C.dim}task {t['id']} · {ses} · ws task attach {t['id']}{C.off}")
        for s in g["servers"]:
            ports = " ".join(f":{p}" for p in s["ports"])
            print(f"  {ports:<12} {s['command']:<16} {C.dim}{s['folder'] or '.'}  pid {s['pid']}{C.off}")
        for e in g["env"]:
            if e["missing"]:
                print(f"  {C.yellow}{e['folder'] or '.'} is missing {', '.join(e['missing'])}{C.off}")
    if report["other"]:
        print(f"{C.dim}Not in a worktree{C.off}")
        for s in report["other"]:
            ports = " ".join(f":{p}" for p in s["ports"])
            print(f"  {ports:<12} {s['command']:<16} {C.dim}pid {s['pid']}{C.off}")
    return 0


def cmd_stop(args, cfg: dict) -> int:
    """End one listener, and the runners that would restart it.

    SIGTERM, then a few seconds of looking. What is still there afterwards is
    reported rather than escalated: SIGKILL gives a process no chance to put
    its lock files and child processes away, so it is a second decision
    (`--force`), never a silent follow-up.
    """
    def finish(status: str, reason: str = "", stopped=(), remaining=()) -> int:
        body = {"status": status, "reason": reason,
                "stopped": [{"pid": p.pid, "command": p.command} for p in stopped],
                "remaining": [{"pid": p.pid, "command": p.command} for p in remaining]}
        if args.json:
            print(json.dumps(body, indent=2))
        elif status == "stopped":
            print(f"{C.green}stopped{C.off} " + ", ".join(f"{p.command} ({p.pid})" for p in stopped))
        elif status == "gone":
            print(f"{C.dim}process {args.pid} had already ended.{C.off}")
        else:
            print(f"{C.red if status == 'refused' else C.yellow}{status}{C.off} {C.dim}{reason}{C.off}")
        return 0 if status in ("stopped", "gone") else 1

    table = process_table()
    target = table.get(args.pid)
    if not alive(target):
        return finish("gone")
    if args.pid <= 1 or args.pid == os.getpid():
        return finish("refused", "that is not a process this tool stops")
    if target.started != " ".join(args.started.split()) or target.command != args.command:
        return finish("refused", f"process {args.pid} is now {target.command}, started "
                                 f"{target.started} — not the one you were shown")
    if is_agent_session(target):
        return finish("refused", f"{target.command} is an agent session, not a dev server; "
                                 f"end it from its own window")
    ancestors: List[int] = []
    cur = target
    while cur is not None and cur.ppid > 1 and len(ancestors) < 6:
        ancestors.append(cur.ppid)
        cur = table.get(cur.ppid)
    cwds = process_cwds([args.pid] + ancestors)
    cwd = cwds.get(args.pid, "")
    wt = worktree_of(cwd) if cwd else None
    known = known_gitdirs(cfg, args.here)
    if not wt or (known is not None and wt["gitdir"].lower() not in known):
        return finish("refused", f"{target.command} ({args.pid}) is not running inside a worktree")

    # Parents first: a runner that outlives its child starts another.
    doomed = list(reversed(restart_chain(args.pid, table, cwds, wt["path"]))) + [target]
    # Re-verify every process's identity immediately before signalling to close
    # the TOCTOU window opened by `lsof`, `git` and `ps` above.
    fresh = process_table([p.pid for p in doomed])
    now_target = fresh.get(target.pid)
    if not alive(now_target):
        return finish("gone")
    if now_target.started != target.started or now_target.command != target.command:
        return finish("refused", f"process {target.pid} changed before it could be stopped")
    doomed = [p for p in doomed
              if alive(fresh.get(p.pid))
              and fresh[p.pid].started == p.started
              and fresh[p.pid].command == p.command]
    sig = signal.SIGKILL if args.force else signal.SIGTERM
    signaled: List[Proc] = []
    for p in doomed:
        try:
            os.kill(p.pid, sig)
            signaled.append(p)
        except ProcessLookupError:
            pass
        except PermissionError:
            return finish("refused", f"not permitted to signal {p.command} ({p.pid})",
                          stopped=signaled, remaining=[q for q in doomed if q not in signaled])

    def still(now: Dict[int, Proc]) -> List[Proc]:
        return [p for p in doomed if alive(now.get(p.pid)) and now[p.pid].started == p.started]

    deadline = time.time() + STOP_WAIT
    left = doomed
    while True:
        left = still(process_table([p.pid for p in doomed]))
        if not left or time.time() >= deadline:
            break
        time.sleep(0.15)
    gone = [p for p in doomed if p not in left]
    if left:
        return finish("still_running",
                      "did not exit when asked" + ("" if args.force else "; --force ends it without asking"),
                      stopped=gone, remaining=left)
    return finish("stopped", stopped=gone)


def cmd_doctor(wts: List[Worktree]) -> int:
    """Show how each repo's base was resolved. A base you can see is correctable."""
    by_repo: Dict[str, List[Worktree]] = {}
    for w in wts:
        by_repo.setdefault(w.repo, []).append(w)
    print(f"{C.dim}how each repo's base branch was resolved{C.off}\n")
    for repo in sorted(by_repo):
        ws = by_repo[repo]
        # The repo's base is what a branch without a PR is measured against;
        # a branch with one is measured against its target, counted below.
        repo_wide = [w for w in ws if w.base_source != "pr"] or ws
        base, src = repo_wide[0].base, repo_wide[0].base_source
        own = sum(1 for w in ws if w.base_source == "pr")
        note = {
            "config":      "pinned in your config",
            "upstream":    "the branch's own upstream",
            "origin/HEAD": "the remote's default branch",
            "guess":       "guessed — no default branch is set on the remote",
            "local":       "no remote — the repo's own main branch",
            "pr":          "every branch here has a PR — each measured against its target",
            "unresolved":  "NOT RESOLVED — ahead/behind and status are unreliable here",
        }.get(src, "")
        if src.startswith("prs("):
            n = src[4:-1]
            note = f"learned from {n} open PRs — outranks the default branch"
        colour = C.red if src in ("unresolved", "guess") else C.dim
        if own and src != "pr":
            note += f"; {own} with a PR measured against its target"
        print(f"  {repo:<30} {C.bold}{base or '—':<34}{C.off} "
              f"{colour}{src:<12}{C.off} {C.dim}{note}{C.off}")
    bad = [w for w in wts if w.base_source in ("unresolved", "guess")]
    if bad:
        print(f"\n{C.yellow}{len(bad)} worktrees have no trustworthy base.{C.off} "
              f"{C.dim}pin one per repo under \"base\" in {config_path()}{C.off}")

    # Who we can ask. This is the first thing to look at when a repo reports
    # no pull requests, and until it was printed the only way to find out was
    # to read the source.
    accts = gh_accounts()
    print()
    if not have("gh"):
        print(f"{C.dim}gh is not installed — every repo shows local state only.{C.off}")
    elif not accts:
        print(f"{C.dim}gh accounts: could not be listed (an older gh). Asking the "
              f"active account only.{C.off}")
    else:
        print(f"{C.dim}gh accounts, in the order each repo is tried:{C.off}")
        for i, (login, host) in enumerate(accts):
            mark = "active" if i == 0 else ""
            tok = "" if account_token((login, host)) else f"  {C.red}no token{C.off}"
            print(f"  {C.bold}{login:<20}{C.off} {C.dim}{host:<16}{mark}{C.off}{tok}")
        if len(accts) > 1:
            print(f"{C.dim}  a repo owned by one of these logins is tried under that "
                  f"account first.{C.off}")
    print_notices()
    return 0


def notice_lines() -> List[str]:
    """The tuples `NOTICES` collects, as sentences a reader can act on."""
    seen = list(dict.fromkeys(NOTICES))
    unseen = sorted({n[1] for n in seen if n[0] == "unseen"})
    out = []
    if unseen:
        who = asked_accounts()
        named = ", ".join(unseen[:6]) + ("\u2026" if len(unseen) > 6 else "")
        whose = " (%s)" % who if who else ""
        which = ("any signed-in GitHub account" if len(gh_accounts()) > 1
                 else "the active GitHub account")
        out.append("%d repos are not visible to %s%s: %s"
                   % (len(unseen), which, whose, named))
    for _, repo, detail in [n for n in seen if n[0] != "unseen"][:5]:
        out.append(f"{repo}: {detail}")
    return out


def cmd_unconfigured() -> int:
    """The envelope for a machine that has not been told where its repos are.

    A valid envelope and not an error, because "nobody has said yet" is a
    state the tool knows how to leave, and a window that renders `exited 2:
    not inside a git repository` has turned a first run into a fault report.
    The candidates ride along so the screen that asks the question arrives
    with the answer already in it.
    """
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import mascot
    face = mascot.face(reclaim_kb=0)
    for k in ("sprite", "frames", "mark_rows"):
        face.pop(k, None)
    found = discover_roots()
    print(json.dumps({
        "version": 1,
        "generated_at": int(time.time()),
        "unconfigured": True,
        "candidates": [{"root": r, "repos": n} for r, n in found],
        "roots": [],
        "config_path": str(config_path()),
        "counts": {}, "reclaim_kb": 0, "total_kb": 0, "measured_disk": False,
        "notices": [], "insights": [], "worktrees": [],
        "headline": "Tell me where your repos are",
        "face": {k: face[k] for k in ("mood", "meaning", "eyes", "tint",
                                      "tint_name", "bob", "gauge", "mark")},
    }))
    return 0


def _locations_file() -> Path:
    return cache_dir() / "locations.json"


def only_finder_litter(path: str) -> bool:
    """A folder with nothing in it but Finder's `.DS_Store`."""
    try:
        return all(n == ".DS_Store" for n in os.listdir(path))
    except OSError:
        return False


def empty_locations(wts: List[Worktree]) -> List[str]:
    """Folders that held worktrees and now hold nothing.

    A location exists for the list only while a worktree is in it, so one
    emptied by Finder, another tool or an older version of this one simply
    vanished: measured, thirteen empty `task-N/` folders under Codex. Every
    parent of a worktree folder is remembered, and a remembered one that is
    empty is reported, so it can be offered as safe to delete.
    """
    try:
        seen = set(json.loads(_locations_file().read_text()))
    except Exception:
        seen = set()
    seen |= {os.path.dirname(w.path) for w in wts if folder_info(w) is not None}
    seen = {p for p in seen if os.path.isdir(p)}
    try:
        _atomic_write(_locations_file(), json.dumps(sorted(seen)))
    except OSError:
        pass
    occupied = {os.path.dirname(w.path) for w in wts}
    return sorted(p for p in seen if p not in occupied and only_finder_litter(p))


def _gitdir_of(folder: str) -> Optional[str]:
    """Where a linked checkout's `.git` file points, or None if it has none."""
    try:
        with open(os.path.join(folder, ".git"), encoding="utf-8", errors="replace") as fh:
            head = fh.read(4096).strip()
    except (OSError, IsADirectoryError):
        return None
    if not head.startswith("gitdir:"):
        return None
    target = head[7:].strip()
    return target if os.path.isabs(target) else os.path.normpath(os.path.join(folder, target))


def leftovers(wts: List[Worktree], measure_sizes: bool = True) -> List[dict]:
    """What a repo's worktree bookkeeping and its folders disagree about.

    `prunable`: git lists a worktree whose folder is gone; `git worktree
    prune` forgets it.

    `unlinked`: a checkout whose `.git` file points at a registration git no
    longer has, usually pruned by `git worktree prune` while the folder was
    on another volume, renamed, or briefly unreadable. Its files are all
    there, and no git command run in it works, so it was on no list: measured,
    3.5GB and 772MB of them beside live worktrees.

    `residue`: a folder that holds nothing but rebuildable output (`.next`,
    `node_modules`, a cache), left by a removal a running process wrote back
    into. Safe to delete by the same rules `clean` uses.

    `orphan`: anything else with files in it, where an agent keeps its
    worktrees, that git has no worktree for.

    Looked for in every folder that holds a repo's worktrees (not only
    `.claude/worktrees`) and in every place worktrees were seen before.
    Reported, never removed here.
    """
    found: List[dict] = []
    reported: set = set()
    try:
        remembered = [p for p in json.loads(_locations_file().read_text()) if isinstance(p, str)]
    except Exception:
        remembered = []
    roots = {canonical(r) for r in (load_config().get("roots") or []) if r}
    home_dir = canonical("~")
    every_listed: set = set()
    per_repo = []
    for gitdir in sorted({w.repo_id for w in wts if w.repo_id}):
        rc, out, _ = git(["worktree", "list", "--porcelain"], gitdir=gitdir)
        if rc != 0:
            continue
        main = str(Path(gitdir).parent)
        repo = Path(gitdir).parent.name
        listed, containers = set(), set()
        for block in out.strip().split("\n\n"):
            lines = block.splitlines()
            path = next((l[9:] for l in lines if l.startswith("worktree ")), "")
            if not path:
                continue
            listed.add(canonical(path))
            if not same_path(path, main):
                containers.add(os.path.dirname(path))
            if any(l == "prunable" or l.startswith("prunable ") for l in lines) and not os.path.isdir(path):
                found.append({"kind": "prunable", "repo": repo, "path": path, "kb": 0,
                              "main": main, "reason": "git lists it, but the folder is gone"})
        agent_home = os.path.join(main, ".claude", "worktrees")
        containers.add(agent_home)
        every_listed |= listed
        per_repo.append((gitdir, main, repo, containers, agent_home))
    # Every place worktrees were seen, for repos whose last worktree is gone.
    extra = set(remembered)
    mains = {canonical(m) for _, m, _, _, _ in per_repo}

    def measure_kb(full: str) -> int:
        return max(du_kb(full), 0) if measure_sizes else -1

    def consider(full: str, repo: str, main: str, agent_place: bool) -> None:
        c = canonical(full)
        if c in reported or c in every_listed or c in mains:
            return
        if os.path.islink(full) or not os.path.isdir(full) or only_finder_litter(full):
            return
        if os.path.isdir(os.path.join(full, ".git")):
            return                                  # a repository of its own
        target = _gitdir_of(full)
        if target is not None:
            if os.path.isdir(target):
                return                              # another repo's live worktree
            owner = os.path.dirname(os.path.dirname(os.path.normpath(target)))   # <main>/.git
            owner_main = os.path.dirname(owner) if os.path.basename(owner) == ".git" else main
            reported.add(c)
            found.append({"kind": "unlinked", "repo": os.path.basename(owner_main) or repo,
                          "path": full, "kb": measure_kb(full), "main": owner_main,
                          "reason": "a checkout git lost track of: its link was pruned, so git "
                                    "cannot say what in it is unsaved"})
            return
        try:
            rebuildable, other = residue(full, limit=1, strict=True)
        except OSError:
            rebuildable, other = [], ["."]
        if rebuildable and not other:
            reported.add(c)
            found.append({"kind": "residue", "repo": repo, "path": full, "kb": measure_kb(full),
                          "main": main,
                          "reason": "only rebuildable output, left behind by a removal"})
        elif agent_place:
            reported.add(c)
            found.append({"kind": "orphan", "repo": repo, "path": full, "kb": measure_kb(full),
                          "main": main,
                          "reason": "a folder with files in it that git has no worktree for"})

    def scannable(container: str) -> bool:
        """A folder of worktrees, not a folder of projects: one that holds a
        repository of its own (the `git worktree add ../x` layout puts
        worktrees beside their repo) is where a person keeps everything
        else too, and is not looked through."""
        c = canonical(container)
        if not os.path.isdir(container) or c in roots or c == home_dir or c in mains \
                or os.path.exists(os.path.join(container, ".git")):
            return False
        try:
            return not any(os.path.isdir(os.path.join(container, n, ".git"))
                           for n in os.listdir(container) if not n.startswith("."))
        except OSError:
            return False

    for gitdir, main, repo, containers, agent_home in per_repo:
        for container in sorted(containers):
            if not scannable(container):
                continue
            try:
                names = sorted(os.listdir(container))
            except OSError:
                continue
            for name in names:
                if not name.startswith("."):
                    consider(os.path.join(container, name), repo, main,
                             same_path(container, agent_home))
    for container in sorted(extra):
        if not scannable(container):
            continue
        try:
            names = sorted(os.listdir(container))
        except OSError:
            continue
        for name in names:
            if not name.startswith("."):
                consider(os.path.join(container, name), "", "", False)
    return found


def cmd_agent(wts: List[Worktree], args) -> int:
    """One envelope with everything an ambient client needs, mood included.

    The face is computed here rather than in whatever draws it, for the same
    reason the page's headline is: a second implementation of the precedence
    rule would disagree with this one the first time either learned a new case,
    and a mascot that contradicts the menu beneath it is worse than no mascot.
    """
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import mascot

    counts: Dict[str, int] = {}
    for w in wts:
        counts[w.status] = counts.get(w.status, 0) + 1
    measured_paths = getattr(args, "measured_paths", None)
    partial = measured_paths is not None
    reclaim = sum(w.reclaim_kb for w in wts if w.reclaim_kb > 0)
    total = sum(w.size_kb for w in wts if w.size_kb > 0)
    # A few measured worktrees are not the whole machine: totals from them
    # would empty the gauge, so the carried figure stands until a full pass.
    if partial:
        reclaim, total = getattr(args, "reclaim_kb", None) or 0, 0
    if not reclaim and getattr(args, "reclaim_kb", None):
        reclaim = args.reclaim_kb
    ungrounded = sum(1 for w in wts if w.base_source in ("unresolved", "guess"))
    share = ungrounded / len(wts) if wts else 0.0

    face = mascot.face(blocked=counts.get("blocked", 0), review=counts.get("review", 0),
                       stale=counts.get("stale", 0), active=counts.get("active", 0),
                       waiting=counts.get("waiting", 0), draft=counts.get("draft", 0),
                       reclaim_kb=reclaim, untrusted_share=share)
    face.pop("sprite", None)          # the client holds the art already
    face.pop("frames", None)
    face.pop("mark_rows", None)

    envelope = {
        "version": 1,
        "generated_at": int(time.time()),
        "counts": counts,
        "reclaim_kb": reclaim,
        "total_kb": total,
        "measured_disk": (not partial) and any(w.size_kb > 0 for w in wts),
        # Present only for a partial measure: which worktrees' sizes are new.
        **({"measured_paths": measured_paths} if partial else {}),
        "notices": notice_lines(),
        "roots": load_config().get("roots", []),
        "empty_locations": empty_locations(wts),
        "leftovers": leftovers(wts, measure_sizes=not getattr(args, "no_size", False)),
        # The sentence, decided here beside the mood it is derived from. A
        # client that wrote its own would rank the same facts a second time.
        "headline": mascot.headline(face["mood"], counts, reclaim, len(wts)),
        # One fact per tag; the headline is the state only. Same source as the
        # page, so the two never disagree about what is worth pointing at.
        "insights": mascot.insights(
            counts, reclaim, sum(w.unpushed_mine for w in wts),
            safe=sum(1 for w in wts if (folder_info(w) or {}).get("verdict") == "safe"),
            unreadable=len({n[1] for n in NOTICES if n[0] == "unseen"})),
        "face": {k: face[k] for k in ("mood", "meaning", "eyes", "tint",
                                      "tint_name", "bob", "gauge", "mark")},
        "worktrees": [
            {"repo": w.repo, "repo_id": w.repo_id, "branch": w.branch, "status": w.status,
             "meaning": MEANING.get(w.status, ""), "path": w.path,
             "ahead": w.ahead, "behind": w.behind, "dirty": w.dirty,
             "deleted": w.deleted,
             "unpushed": w.unpushed, "unpushed_mine": w.unpushed_mine,
             "solo_log": w.solo_log,
             "age_days": w.age_days,
             "last_commit": w.last_commit, "base": w.base,
             "base_source": w.base_source, "primary": w.primary, "removal": removal_info(w),
             "folder": folder_info(w),
             # Both of the reasons `git worktree remove` will always refuse.
             # A client that does not know them offers a button that cannot
             # work and reports "nothing to do" when it is pressed.
             "is_base": w.is_base,
             "locked": w.locked, "origin": w.origin, "in_use": w.in_use,
             "created": w.created, "head_moved": w.head_moved,
             "size_kb": w.size_kb, "reclaim_kb": w.reclaim_kb,
             # Why this repo's PR data is incomplete, if it is: the inbox's
             # "couldn't check" row. Empty when it was read in full.
             "pr_unknown": w.pr_unknown,
             "pr": (asdict(w.pr) if w.pr else None),
             "pr_activity": (asdict(w.pr_activity) if w.pr_activity else None)}
            for w in wts],
    }
    print(json.dumps(envelope))
    # The last whole answer, for `ws inbox --quick` (and the app without the
    # daemon) to rank PRs and cleanup without running all of this again.
    if not partial:
        try:
            _atomic_write(cache_dir() / "last-envelope.json", json.dumps(envelope))
        except OSError:
            pass
    return 0


def write_config_keys(values: Dict[str, Any]) -> Path:
    """Set or (with None) remove keys, keeping the rest of the file."""
    p = config_path()
    cfg: Dict[str, Any] = {}
    if p.exists():
        try:
            cfg = json.loads(p.read_text())
        except (OSError, ValueError):
            cfg = {}
    for k, v in values.items():
        if v is None:
            cfg.pop(k, None)
        else:
            cfg[k] = v
    _atomic_write(p, json.dumps(cfg, indent=2) + "\n")
    return p


def _usd_arg(v: str, flag: str) -> Optional[float]:
    if v.strip().lower() in ("off", "none", "0", ""):
        return None
    try:
        f = float(v.lstrip("$"))
    except ValueError:
        die(f"{flag} takes dollars (like 5 or 2.50) or off")
    if f <= 0:
        die(f"{flag} must be more than 0, or off")
    return f


def cmd_config(args) -> int:
    p = config_path()
    caps = {}
    if getattr(args, "agent_max_running", None) is not None:
        if args.agent_max_running < 1:
            die("--agent-max-running must be 1 or more")
        caps["agent_max_running"] = args.agent_max_running
    if getattr(args, "agent_cost_cap_session", None) is not None:
        caps["agent_cost_cap_session"] = _usd_arg(args.agent_cost_cap_session,
                                                  "--agent-cost-cap-session")
    if getattr(args, "agent_cost_cap_day", None) is not None:
        caps["agent_cost_cap_day"] = _usd_arg(args.agent_cost_cap_day, "--agent-cost-cap-day")
    if caps:
        written = write_config_keys(caps)
        for k, v in caps.items():
            print(f"{k} = {'off' if v is None else v}")
        print(f"{C.dim}in {written}{C.off}")
        return 0
    if getattr(args, "clear_roots", False):
        written = write_roots([])
        print(f"roots cleared in {written}")
        return 0
    if getattr(args, "clear_cache", False):
        files, size = clear_cache()
        print(f"removed {files} cache file{'s' if files != 1 else ''} "
              f"({human(size // 1024)}) from {cache_dir()}")
        print(f"{C.dim}config at {p} was not touched.{C.off}")
        return 0
    if getattr(args, "roots", None):
        written = write_roots(args.roots)
        print(f"roots set in {written}")
        for r in load_config().get("roots", []):
            print(f"  {r}")
        return 0
    if args.init:
        if p.exists() and not args.force:
            die(f"{p} already exists (use --force to overwrite)")
        # Found, not guessed. This used to write `~/dev` whatever was on the
        # machine, so a laptop that keeps its code anywhere else got a config
        # naming a folder that did not exist and a sentence telling it to fix
        # the thing it had just been handed.
        found = discover_roots()
        write_roots([r for r, _ in found])
        print(f"wrote {p}")
        if found:
            for root, n in found:
                print(f"  {root}  {C.dim}{n} repo{'s' if n != 1 else ''}{C.off}")
            print(f"{C.dim}run `ws` from anywhere.{C.off}")
        else:
            print(f"{C.dim}no repositories found in the usual places. add the "
                  f"directories holding yours to \"roots\", or run "
                  f"`ws config --roots ~/where/they/are`.{C.off}")
        return 0
    print(f"{C.dim}# {p}{'' if p.exists() else '  (not created yet)'}{C.off}")
    print(json.dumps(load_config(), indent=2))
    return 0


# ─────────────────────────────────────────────────────────────────────────────
# Entry
# ─────────────────────────────────────────────────────────────────────────────

HIDDEN_BY_DEFAULT = (MERGED, EMPTY, TRUNK)

EPILOG = """\
examples
  ws                     what is in flight, here or everywhere
  ws --all               include finished, empty and trunk
  ws size                disk held per worktree, and what is reclaimable
  ws clean --stale       free build output from forgotten work (dry run)
  ws clean --stale --yes and actually free it
  ws reap                list finished worktrees; --yes removes them
  ws push --path P       send commits that exist only on this machine
  ws doctor              show how each repo's base branch was resolved
  ws config --init       scan every repo under a set of roots

ws never fetches, never writes to a repo except through `git worktree remove`,
and never deletes an ignored file it does not recognise as reproducible.
"""


def add_global_flags(p: argparse.ArgumentParser, after_verb: bool = False) -> None:
    """The flags that mean the same thing wherever they appear on the line.

    Added once to the top parser with real defaults, and again to every
    subparser with `SUPPRESS`. Without the second copy argparse rejects
    `ws clean --json` outright — flags declared before `add_subparsers`
    are simply not accepted after the verb — and "clean, as JSON" is the order
    almost everyone types. `SUPPRESS` is what makes the second copy safe: it
    leaves the attribute unset when the flag is absent, so a subparser can no
    longer overwrite a value given *before* the verb with its own default.
    """
    d = dict(default=argparse.SUPPRESS) if after_verb else {}
    p.add_argument("--repo", action="append", metavar="NAME", **d,
                   help="limit to repos whose name contains NAME (repeatable)")
    p.add_argument("--all", action="store_true", **d,
                   help="include finished/empty/trunk")
    p.add_argument("--here", action="store_true", **d,
                   help="only the current repo, ignoring configured roots")
    p.add_argument("--json", action="store_true", **d,
                   help="machine-readable output; with a change verb, the plan as JSON")
    p.add_argument("--size", action="store_true", **d,
                   help="measure disk in the default view")
    p.add_argument("--stale-days", type=int, metavar="N", **d,
                   help="staleness threshold")
    p.add_argument("--color", choices=["auto", "always", "never"],
                   **(d or dict(default="auto")))
    p.add_argument("--progress", action="store_true", **d,
                   help="write 'wt-progress DONE TOTAL LABEL' to stderr as work is done; "
                        "for a caller that is drawing its own progress bar")
    p.add_argument("--refresh", action="store_true", **d,
                   help="ignore every cache: re-measure disk and re-derive history")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ws", description="what am I in the middle of, and what is it costing me?",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"ws (work-state) {VERSION}")
    add_global_flags(p)

    # The globals repeated on each verb, so they parse on either side of it.
    after = argparse.ArgumentParser(add_help=False)
    add_global_flags(after, after_verb=True)

    sub = p.add_subparsers(dest="cmd", parser_class=argparse.ArgumentParser)

    sub.add_parser("size", parents=[after],
                   help="disk held per worktree, biggest first")

    rp = sub.add_parser("reap", parents=[after], help="remove finished worktrees")
    rp.add_argument("--yes", "--prune", action="store_true", dest="yes",
                    help="actually remove them (default is a dry run)")
    rp.add_argument("--force", action="store_true",
                    help="also reap worktrees with uncommitted or unpushed work")
    rp.add_argument("--discard-precious", action="store_true",
                    help="delete ignored .env files, keys and other local-only config "
                         "with the worktree, instead of setting them aside first")
    rp.add_argument("--discard-changes", action="store_true",
                    help="for a merged PR whose commits all landed: save its uncommitted "
                         "changes as a patch, then remove it anyway")
    rp.add_argument("--folders", action="store_true",
                    help="treat worktrees as folders: also remove unfinished ones whose "
                         "commits are all on a remote, since their branch survives")
    rp.add_argument("--discard-work", action="store_true",
                    help="you are done with these folders: remove them even with unsaved work. "
                         "edits are saved as a patch, commits stay on their branch or are "
                         "bundled, and unrecognised files too large to set aside are deleted")
    rp.add_argument("--discard-unknown", action="store_true",
                    help="delete ignored files that cannot be classified as regenerable "
                         "with the worktree, instead of setting them aside first")
    rp.add_argument("--fetch", action="store_true",
                    help="ask each repo's remote what it has now before reviewing "
                         "(a few seconds at most); needs --path")
    rp.add_argument("--delete-branch", action="store_true",
                    help="also delete a removed worktree's branch when it merged "
                         "or has nothing of its own")
    rp.add_argument("--plan", metavar="HASH",
                    help="the plan hash from a --json dry run; --yes refuses to run if "
                         "what it would remove no longer matches")
    rp.add_argument("--path", metavar="P", action="append",
                    help="only this worktree (repeatable). the safe unit: one "
                         "decision about one thing, rather than a whole sweep")

    cl = sub.add_parser("clean", parents=[after],
                        help="reclaim regenerable build output")
    cl.add_argument("--yes", action="store_true",
                    help="actually delete (default is a dry run)")
    cl.add_argument("--stale", action="store_true",
                    help="only forgotten or finished worktrees")
    cl.add_argument("--verbose", "-v", action="store_true", help="list every path")
    cl.add_argument("--path", metavar="P", action="append",
                    help="only this worktree (repeatable)")
    cl.add_argument("--list-unknown", action="store_true",
                    help="show ignored paths ws refuses to classify")
    cl.add_argument("--plan", metavar="HASH",
                    help="the plan hash from a --json dry run; --yes refuses to run if "
                         "what it would delete no longer matches")

    ps = sub.add_parser("push", parents=[after],
                        help="send commits that exist only on this machine")
    ps.add_argument("--yes", action="store_true",
                    help="actually push (default is a dry run)")
    ps.add_argument("--path", metavar="P", action="append",
                    help="the worktree to push (repeatable). required: this is "
                         "the one verb that writes to a remote, so it is never "
                         "a sweep over whatever happened to be in scope")
    ps.add_argument("--plan", metavar="HASH",
                    help="the plan hash from a --json dry run; --yes refuses to run "
                         "if what it would push no longer matches")

    ul = sub.add_parser("unlock", parents=[after],
                        help="release a worktree lock left by a session that has ended")
    ul.add_argument("--path", metavar="P", action="append", required=True)
    ul.add_argument("--force", action="store_true",
                    help="unlock even when the lock names a process that is still running")
    pr = sub.add_parser("prune", parents=[after],
                        help="forget worktrees git lists whose folders are gone")
    pr.add_argument("--path", metavar="P", action="append",
                    help="any checkout of the repo")
    pr.add_argument("--residue", metavar="DIR", action="append",
                    help="a leftover folder holding only rebuildable output, to delete")
    pr.add_argument("--yes", action="store_true", help="actually prune; default is a dry run")
    sub.add_parser("doctor", parents=[after],
                   help="explain base-branch resolution per repo")

    sub.add_parser("disk", parents=[after],
                   help="developer disk outside worktrees: simulators, Xcode, build and app caches")
    sub.add_parser("ports", parents=[after],
                   help="dev servers listening right now, by worktree")
    st = sub.add_parser("stop", parents=[after],
                        help="stop one listening process inside a worktree")
    st.add_argument("--pid", type=int, required=True)
    st.add_argument("--started", required=True, metavar="WHEN",
                    help="the start time `ports` reported for it; a reused pid will not match")
    st.add_argument("--command", required=True, metavar="NAME",
                    help="the command `ports` reported for it")
    st.add_argument("--force", action="store_true",
                    help="SIGKILL instead of SIGTERM, for one that ignored the first ask")

    ag = sub.add_parser("agent", parents=[after],
                        help="one JSON envelope for an ambient client")
    ag.add_argument("--no-size", action="store_true", help="skip measuring disk")
    ag.add_argument("--reclaim-kb", type=int, metavar="N",
                    help="use this reclaimable total instead of measuring. lets a "
                         "long-running client refresh counts often and disk rarely, "
                         "without the gauge falsely emptying in between")
    ag.add_argument("--measure", metavar="PATH", action="append",
                    help="with --no-size: measure only these worktrees (repeatable). "
                         "lets a client that holds the other sizes see a new "
                         "worktree's size now instead of at the next full measure")
    # `ws agent` alone is the envelope (what the app and the daemon run);
    # `ws agent <verb>` drives coding agents (M5, `wsagent.py`).
    asub = ag.add_subparsers(dest="agent_cmd", parser_class=argparse.ArgumentParser)
    a_st = asub.add_parser("start", parents=[after],
                           help="start Claude Code or Codex in a task's tmux session with a brief")
    a_st.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    a_st.add_argument("--agent", dest="tool", choices=["claude", "codex"], required=True)
    a_st.add_argument("--brief", required=True, help="the agent's first message")
    asub.add_parser("ls", parents=[after], help="agent runs, their state and cost (--all: ended too)")
    a_rp = asub.add_parser("reply", parents=[after], help="type a reply into a waiting agent")
    a_rp.add_argument("run", metavar="TASK|RUN")
    a_rp.add_argument("text", nargs="+", help="what to send (Enter is pressed after it)")
    a_rp.add_argument("--force", action="store_true", help="send even past a reached cost cap")
    a_sp = asub.add_parser("stop", parents=[after],
                           help="stop an agent work-state started (shows what first; --yes does it)")
    a_sp.add_argument("run", metavar="TASK|RUN")
    a_sp.add_argument("--yes", action="store_true", help="actually stop it")
    a_sp.add_argument("--if-queued", action="store_true",
                      help="only if it is still queued: refuse once it has started")
    a_dr = asub.add_parser("drain", parents=[after], help="start queued runs that have a free slot")
    a_dr.add_argument("--quiet", action="store_true")

    hk = sub.add_parser("hook", help="what agent hooks run: ws hook claude|codex [event] (always exits 0)")
    hk.add_argument("hook_args", nargs=argparse.REMAINDER)
    hs = sub.add_parser("hooks", parents=[after],
                        help="add work-state's hooks to Claude Code and Codex configs (diff first)")
    hs.add_argument("hooks_cmd", nargs="?", choices=["install", "status", "uninstall"],
                    default="status")
    hs.add_argument("--yes", action="store_true", help="write the change (default: show the diff)")
    hs.add_argument("--only", choices=["claude", "codex"], help="one tool only")
    hs.add_argument("--claude-settings", metavar="PATH",
                    help="default $CLAUDE_CONFIG_DIR/settings.json, else ~/.claude/settings.json")
    hs.add_argument("--codex-config", metavar="PATH",
                    help="default $CODEX_HOME/config.toml, else ~/.codex/config.toml")
    ib = sub.add_parser("inbox", parents=[after], help="what needs you, ranked")
    ib.add_argument("inbox_cmd", nargs="?", choices=["dismiss"], help="dismiss KEY: hide one item")
    ib.add_argument("key", nargs="?", help="the item's key (from --json)")
    ib.add_argument("--quick", action="store_true",
                    help="agents and tasks only, without running the engine (no PRs or cleanup)")

    tk = sub.add_parser("task", parents=[after],
                        help="start a task: branch, worktree, env, install, port, server")
    tsub = tk.add_subparsers(dest="task_cmd", parser_class=argparse.ArgumentParser)
    tn = tsub.add_parser("new", parents=[after],
                         help="from an issue, a PR, a branch or a title to a ready checkout")
    tn.add_argument("intent", metavar="ISSUE|PR|BRANCH|TITLE",
                    help='"#388", "acme/web#388", a PR or issue URL, a branch name, '
                         'or a title in quotes')
    tn.add_argument("--serve", action="store_true",
                    help="start the dev command (.wt.toml `dev`) on the leased $PORT")
    tn.add_argument("--no-install", action="store_true", help="skip the install step")
    tn.add_argument("--dry-run", action="store_true", help="show the plan and stop")
    tn.add_argument("--kind", choices=["feature", "review", "fix", "spike"],
                    help="what sort of work (default: from the source)")
    tn.add_argument("--agent", choices=["claude", "codex"],
                    help="with --brief, start this agent in the task's session")
    tn.add_argument("--brief", help="the agent's first message (needs --agent)")
    tsub.add_parser("ls", parents=[after], help="tasks in the store (--all includes done ones)")
    td = tsub.add_parser("done", parents=[after],
                         help="stop its server, release its port, show the delete review")
    td.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    td.add_argument("--kill-session", action="store_true",
                    help="end its tmux session even if a window is still running something")
    ta = tsub.add_parser("attach", parents=[after], help="join the task's tmux session here")
    ta.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    ta.add_argument("window", nargs="?", help="a window to land on (shell, server, ...)")
    ta.add_argument("--print", action="store_true", help="print the tmux command instead")
    to = tsub.add_parser("open", parents=[after],
                         help="the task's session in a new window of your terminal app")
    to.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    to.add_argument("window", nargs="?", help="a window to land on")
    to.add_argument("--terminal", metavar="BUNDLE_ID",
                    help="the terminal app the window is wanted in (default $WS_TERMINAL, "
                         "else Terminal); only Terminal can be told what to run, others fall "
                         "back to it and say so")
    to.add_argument("--print", action="store_true", help="print what would run instead")
    tl = tsub.add_parser("logs", parents=[after], help="the task's server output")
    tl.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    tl.add_argument("-f", "--follow", action="store_true", help="keep reading as it grows")
    tl.add_argument("-n", "--lines", type=int, default=100, metavar="N",
                    help="how many lines from the end (default 100)")
    tsh = tsub.add_parser("sh", parents=[after],
                          help="run a command in a new window of the task's session")
    tsh.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    tsh.add_argument("command", nargs=argparse.REMAINDER, metavar="-- COMMAND",
                     help="what to run, after --")

    ttl = tsub.add_parser("timeline", parents=[after],
                          help="what happened to the task, newest first (read-only)")
    ttl.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    ttl.add_argument("-n", "--lines", type=int, default=100, metavar="N",
                     help="how many events (default 100)")
    tdf = tsub.add_parser("diff", parents=[after],
                          help="the task's commits and changed files against its base (read-only)")
    tdf.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    tdf.add_argument("--file", metavar="PATH", help="that one file's patch")

    def merge_flags(sp: argparse.ArgumentParser) -> None:
        g = sp.add_mutually_exclusive_group()
        for m in ("merge", "squash", "rebase"):
            g.add_argument(f"--{m}", dest="method", action="store_const", const=m,
                           help=f"merge by {m} (default: the repo's own default method)")
        sp.add_argument("--sha", metavar="SHA",
                        help="merge only if the PR's head is still this commit (the one "
                             "you were shown)")

    tpr = tsub.add_parser("pr", parents=[after],
                          help="open the task's PR (title and body drafted from the task), "
                               "or adopt the one already open")
    tpr.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    tpr.add_argument("--draft", action="store_true", help="open it as a draft")
    tpr.add_argument("--yes", action="store_true", help="actually open it (default: show the draft)")
    tck = tsub.add_parser("checks", parents=[after],
                          help="the PR's checks (yours vs repo-wide), review and mergeability")
    tck.add_argument("task", metavar="TASK", nargs="?", help="task id, branch or worktree path")
    tmg = tsub.add_parser("merge", parents=[after],
                          help="merge the task's PR when green and reviewed, at the head "
                               "whose checks were read")
    tmg.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    tmg.add_argument("--yes", action="store_true", help="actually merge (default: show what would)")
    merge_flags(tmg)

    ld = sub.add_parser("land", parents=[after],
                        help="push → PR → checks → merge → cleanup offer, one step at a time")
    ld.add_argument("task", metavar="TASK", help="task id, branch or worktree path")
    ld.add_argument("--yes", action="store_true",
                    help="act (default: show each step and stop before the first that acts)")
    ld.add_argument("--draft", action="store_true", help="open the PR as a draft")
    ld.add_argument("--wait", type=float, default=0, metavar="SECONDS",
                    help="wait up to this long for running checks before stopping")
    merge_flags(ld)

    dm = sub.add_parser("daemon", help="the optional background service the app can subscribe to")
    dm.add_argument("action", choices=["run", "status", "stop"],
                    help="run: serve in the foreground (launchd runs this); "
                         "status: is one listening; stop: ask it to exit")
    dm.add_argument("--socket", metavar="PATH",
                    help="socket path (default: $WS_SOCKET, else ~/.local/share/wt-manager/ws.sock)")
    dm.add_argument("--db", metavar="PATH", help="task store (default: beside the socket's default)")
    dm.add_argument("--interval", type=float, default=60.0, metavar="S",
                    help="seconds between counts refreshes (default 60)")
    dm.add_argument("--disk-interval", type=float, default=3600.0, metavar="S",
                    help="seconds between disk measures (default 3600)")

    cf = sub.add_parser("config", help="show or create the config file")
    cf.add_argument("--init", action="store_true", help="write a starter config")
    cf.add_argument("--force", action="store_true", help="overwrite an existing one")
    cf.add_argument("--roots", metavar="DIR", action="append",
                    help="set the directories to scan for repos (repeatable). "
                         "everything else in the config is kept")
    cf.add_argument("--clear-roots", action="store_true",
                    help="stop watching all folders; other settings are kept")
    cf.add_argument("--clear-cache", action="store_true",
                    help="remove every cache file (PR data, sizes, history); config stays")
    cf.add_argument("--agent-max-running", type=int, metavar="N",
                    help="agents work-state runs at once before it queues (default 2)")
    cf.add_argument("--agent-cost-cap-session", metavar="USD|off",
                    help="per-run cost at which a run is marked capped (replies need --force)")
    cf.add_argument("--agent-cost-cap-day", metavar="USD|off",
                    help="daily cost after which queued runs wait")
    return p


# ─────────────────────────────────────────────────────────────────────────────
# `disk`: the developer disk outside any worktree.
#
# Worktrees are where build output starts, not where most of it ends up. On
# the machine this was written on, worktree folders held 71GB while simulator
# data held 50GB and ~/Library/Caches 71GB, and a census of worktrees alone
# answered "where did my space go?" with a third of the answer. This verb
# measures the rest and says what each is. It never deletes: these belong
# to other tools, and each has its own way to clean that keeps it consistent.
# ─────────────────────────────────────────────────────────────────────────────

KEEP, REBUILDS, REVIEW = "keep", "rebuilds", "review"


def _size_text_to_kb(text: str) -> int:
    """`40G`, `512M`, `10737418240` (bytes) -> KB; -1 if unreadable."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGT]?)i?B?\s*", text or "", re.I)
    if not m:
        return -1
    n, unit = float(m.group(1)), m.group(2).upper()
    if not unit:
        return int(n / 1024)
    return int(n * {"K": 1, "M": 1024, "G": 1024 ** 2, "T": 1024 ** 3}[unit])


def disk_plan(home: str, sims: Optional[dict], env: Dict[str, str]) -> List[dict]:
    """What to measure and what each one is, without touching the disk.

    `sims` is `xcrun simctl list devices -j` parsed, or None. Pure, so what
    the verb claims about each folder is testable apart from `du`.
    """
    h = lambda *p: os.path.join(home, *p)
    items: List[dict] = []

    def add(group, name, path, kind, note, how=""):
        items.append({"group": group, "name": name, "path": path, "kind": kind,
                      "note": note, "how": how, "kb": -1})

    lib_dev = h("Library", "Developer")
    add("Xcode", "DerivedData", os.path.join(lib_dev, "Xcode", "DerivedData"), REBUILDS,
        "Xcode build output for every project", "rm -rf ~/Library/Developer/Xcode/DerivedData")
    add("Xcode", "Device support", os.path.join(lib_dev, "Xcode", "iOS DeviceSupport"), REBUILDS,
        "symbols copied from each iOS version a device ran; old versions are dead weight",
        "delete the folders for iOS versions you no longer test on")
    add("Xcode", "Archives", os.path.join(lib_dev, "Xcode", "Archives"), REVIEW,
        "built releases with their symbols; a shipped one may be the only copy of its dSYM",
        "Xcode > Organizer > Archives")
    add("Simulators", "Simulator caches", os.path.join(lib_dev, "CoreSimulator", "Caches"), REBUILDS,
        "dyld and runtime caches", "xcrun simctl runtime dyld_shared_cache remove --all")

    # One row per simulator: they differ by an order of magnitude, and which
    # one is worth erasing depends on when it last ran and what it holds.
    now = time.time()
    for runtime, devices in ((sims or {}).get("devices") or {}).items():
        for d in devices or []:
            path = d.get("dataPath") or ""
            if not path:
                continue
            dev_dir = os.path.dirname(path)
            booted = d.get("lastBootedAt") or ""
            age = None
            if booted:
                with contextlib.suppress(ValueError):
                    age = int((now - calendar.timegm(time.strptime(booted[:19], "%Y-%m-%dT%H:%M:%S"))) / 86400)
            rt = runtime.rsplit(".", 1)[-1].replace("-", " ", 1).replace("-", ".")
            if not d.get("isAvailable", True):
                kind, note, how = REBUILDS, f"{rt}: its runtime is gone, so it cannot run", \
                    "xcrun simctl delete unavailable"
            elif d.get("state") == "Booted":
                kind, note, how = KEEP, f"{rt}: running now", ""
            else:
                when = ("never booted" if age is None else
                        "booted today" if age < 1 else f"last booted {age} day{'s' if age != 1 else ''} ago")
                kind = REVIEW
                note = f"{rt}: {when}; erasing loses its installed apps and sign-ins"
                how = f"xcrun simctl erase {d.get('udid', '')}"
            add("Simulators", d.get("name") or "simulator", dev_dir, kind, note, how)

    # A capped cache is not growth: it stops at its cap and evicts, and
    # deleting it buys back a cache you will rebuild one compile at a time.
    cap = _size_text_to_kb(env.get("SCCACHE_CACHE_SIZE", "10G"))
    sccache_dir = env.get("SCCACHE_DIR") or h("Library", "Caches", "Mozilla.sccache")
    add("Build caches", "sccache", sccache_dir, KEEP,
        f"shared Rust compile cache, capped at {human(cap) if cap > 0 else 'its default'}; "
        "it evicts on its own", "sccache --zero-stats; lower SCCACHE_CACHE_SIZE to shrink it")
    add("Build caches", "Cargo registry", h(".cargo", "registry"), REBUILDS,
        "downloaded crate sources", "cargo cache --autoclean (cargo-cache), or delete registry/cache")
    add("Build caches", "Cargo git", h(".cargo", "git"), REBUILDS, "git dependencies", "")
    add("Build caches", "Gradle", h(".gradle", "caches"), REBUILDS,
        "dependency and build caches for every Gradle project", "delete ~/.gradle/caches (stop Gradle daemons first)")
    add("Build caches", "pnpm store", h("Library", "pnpm", "store"), REBUILDS,
        "content-addressed packages every pnpm project links to", "pnpm store prune")
    add("Build caches", "npm cache", h(".npm"), REBUILDS, "downloaded packages", "npm cache clean --force")
    add("Build caches", "SwiftPM", h("Library", "Caches", "org.swift.swiftpm"), REBUILDS,
        "Swift package checkouts and manifests", "")
    add("Build caches", "CocoaPods", h("Library", "Caches", "CocoaPods"), REBUILDS,
        "pod downloads", "pod cache clean --all")
    add("Build caches", "Homebrew", h("Library", "Caches", "Homebrew"), REBUILDS,
        "downloaded bottles", "brew cleanup --prune=all")
    return items


def _library_cache_rows(home: str, claimed: set, min_kb: int = 512 * 1024) -> List[dict]:
    """Everything else in ~/Library/Caches over `min_kb`, biggest first. Apps
    own these; a folder whose name says it is to be deleted is said to be."""
    base = os.path.join(home, "Library", "Caches")
    try:
        names = [n for n in os.listdir(base) if not n.startswith(".")]
    except OSError:
        return []
    paths = [os.path.join(base, n) for n in names if os.path.join(base, n) not in claimed
             and os.path.isdir(os.path.join(base, n)) and not os.path.islink(os.path.join(base, n))]
    sizes = du_many(paths, timeout=300)
    rows = []
    for p in paths:
        kb = sizes.get(p, -1)
        if kb < min_kb:
            continue
        n = os.path.basename(p)
        doomed = bool(re.search(r"(delete|trash|old|backup)$", n, re.I)) or n.endswith(".ShipIt")
        rows.append({"group": "App caches", "name": n, "path": p,
                     "kind": REBUILDS if doomed else REVIEW,
                     "note": ("left over from an update or a cleanup that did not finish"
                              if doomed else "an app's cache; it refills as the app is used"),
                     "how": "quit the app, then delete the folder" if doomed else "",
                     "kb": kb})
    return sorted(rows, key=lambda r: -r["kb"])


def fold_small_simulators(items: List[dict], under_kb: int = 200 * 1024) -> List[dict]:
    """A fresh simulator is ~17MB, and Xcode makes one per device model: a
    dozen lines of nothing to decide. Under `under_kb`, they are one line."""
    small = [i for i in items if i["group"] == "Simulators" and i.get("how", "").startswith("xcrun simctl erase")
             and 0 <= i["kb"] < under_kb]
    if len(small) < 2:
        return items
    rest = [i for i in items if i not in small]
    rest.append({"group": "Simulators", "name": f"{len(small)} small simulators", "path": "",
                 "kind": REVIEW, "kb": sum(i["kb"] for i in small),
                 "note": "each under " + human(under_kb) + "; not worth a decision", "how": ""})
    return rest


def cmd_disk(args) -> int:
    home = os.path.expanduser("~")
    sims = None
    rc, out, _ = sh(["xcrun", "simctl", "list", "devices", "-j"], timeout=20)
    if rc == 0 and out:
        with contextlib.suppress(ValueError):
            sims = json.loads(out)
    items = [i for i in disk_plan(home, sims, dict(os.environ)) if os.path.isdir(i["path"])]
    # One du per path, side by side: a simulator's data and a 40GB cache are
    # independent, and one slow folder must not hold the others' numbers.
    with futures.ThreadPoolExecutor(max_workers=8) as pool:
        for item, kb in zip(items, pool.map(lambda i: du_kb(i["path"], timeout=300), items)):
            item["kb"] = kb
    items += _library_cache_rows(home, {i["path"] for i in items})
    items = fold_small_simulators([i for i in items if i["kb"] != 0])
    try:
        st = os.statvfs(home)
        free_kb = st.f_bavail * st.f_frsize // 1024
    except OSError:
        free_kb = -1
    if args.json:
        print(json.dumps({"free_kb": free_kb, "items": items}, indent=2))
        return 0
    order = ["Simulators", "Xcode", "Build caches", "App caches"]
    tint = {KEEP: C.dim, REBUILDS: C.green, REVIEW: C.yellow}
    for group in order:
        rows = sorted((i for i in items if i["group"] == group), key=lambda r: -r["kb"])
        if not rows:
            continue
        total = sum(r["kb"] for r in rows if r["kb"] > 0)
        print(f"\n{C.bold}{group}{C.off}  {C.dim}{human(total)}{C.off}")
        for r in rows:
            size = human(r["kb"]) if r["kb"] >= 0 else "?"
            print(f"  {size:>7}  {tint[r['kind']]}{r['kind']:<8}{C.off} {r['name'][:34]:<34} "
                  f"{C.dim}{r['note']}{C.off}")
            if r["how"] and r["kind"] != KEEP:
                print(f"  {'':>7}  {'':<8} {'':<34} {C.dim}→ {r['how']}{C.off}")
    measured = sum(i["kb"] for i in items if i["kb"] > 0)
    rebuilds = sum(i["kb"] for i in items if i["kb"] > 0 and i["kind"] == REBUILDS)
    print(f"\n{human(measured)} measured outside worktrees, {human(rebuilds)} of it rebuilds on its own"
          + (f"; {human(free_kb)} free" if free_kb >= 0 else ""))
    print(f"{C.dim}nothing was deleted: each line says how its own tool cleans it. "
          f"Worktrees are in `ws size`.{C.off}")
    return 0


def cmd_daemon(args) -> int:
    """`ws daemon run|status|stop`.

    Optional by design: every other command reads git itself and never asks
    whether a daemon is up, so stopping it changes nothing for the terminal.
    """
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import wsdaemon
    path = Path(args.socket).expanduser() if args.socket else wsdaemon.default_socket_path()
    if args.action == "run":
        try:
            d = wsdaemon.Daemon(socket_path=path, db_path=args.db and Path(args.db).expanduser(),
                                interval=args.interval, disk_interval=args.disk_interval,
                                version=VERSION)
            d.bind()
        except (RuntimeError, OSError) as e:
            die(f"daemon: {e}")
        # launchd stops an agent with SIGTERM; answer it like `daemon stop`,
        # so the socket file goes with the process instead of outliving it.
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=d.stop, daemon=True).start())
        print(f"ws daemon {VERSION} listening on {path}", file=sys.stderr, flush=True)
        try:
            d.serve()
        except KeyboardInterrupt:
            pass
        return 0
    try:
        if args.action == "status":
            st = wsdaemon.request("status", path=path)
        else:
            st = wsdaemon.request("shutdown", path=path)
    except (OSError, ConnectionError, ValueError, wsdaemon.RpcError):
        if args.json:
            print(json.dumps({"running": False, "socket": str(path)}))
        else:
            print(f"ws daemon: not running ({path}). Every command still works without it.")
        return 1
    if args.json:
        print(json.dumps(dict(st, running=True) if args.action == "status" else st))
    elif args.action == "status":
        last = st.get("last_refresh") or {}
        when = time.strftime("%H:%M:%S", time.localtime(last["at"])) if last.get("at") else "not yet"
        print(f"ws daemon {st.get('version')} running, pid {st.get('pid')}, "
              f"{st.get('subscribers', 0)} subscribed, last refresh {when}"
              + ("" if last.get("ok", True) else f" (failed: {last.get('error')})"))
    else:
        print("ws daemon: stopping")
    return 0


def cmd_task(args, cfg: dict) -> int:
    """`ws task new|ls|done`, in the sibling module `wstask.py`.

    It is handed this module rather than importing it: run as a script this
    file is `__main__`, and a second import would be a second engine.
    """
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import wstask
    wstask.bind(sys.modules[__name__])
    if not getattr(args, "task_cmd", None):
        args.task_cmd = "ls"
    if args.cmd == "land" or args.task_cmd in ("pr", "checks", "merge"):
        import wsland
        wsland.bind(sys.modules[__name__], wstask)
        if args.cmd == "land":
            args.land_cmd = "land"
        return wsland.run(args)
    return wstask.run(args, cfg)


def cmd_inbox(args, cfg: dict) -> int:
    """`ws inbox`: from the daemon when it runs (it holds the envelope already),
    else assembled here -- agents and tasks from the store, the rest from one
    engine run (skipped with --quick)."""
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import wsdaemon
    import wsagent
    import wsinbox
    import wstask
    wsagent.bind(sys.modules[__name__])
    if getattr(args, "inbox_cmd", None) == "dismiss":
        if not args.key:
            die("ws inbox dismiss KEY  (keys are in `ws inbox --json`)")
        try:
            wsdaemon.request("inbox.dismiss", {"key": args.key})
        except (OSError, ConnectionError, ValueError, wsdaemon.RpcError):
            store = wstask.open_store()
            store.mark_seen("inbox:" + args.key)
            store.close()
        print(f"dismissed {args.key}")
        return 0
    inbox = None
    try:
        inbox = wsdaemon.request("inbox", {"refresh_agents": True}, timeout=10)
    except (OSError, ConnectionError, ValueError, wsdaemon.RpcError):
        inbox = None
    if inbox is None:
        env = None
        cached = cache_dir() / "last-envelope.json"
        if args.quick and cached.exists():
            # The last whole engine answer, however old; the inbox says so.
            try:
                env = json.loads(cached.read_text())
            except (OSError, ValueError):
                env = None
        elif not args.quick:
            try:
                env = wsdaemon.run_engine([sys.executable, os.path.realpath(__file__)],
                                          ["--no-size"], timeout=180)
            except wsdaemon.RpcError as e:
                warn(f"engine: {e.message}; showing agents and tasks only")
        try:
            store = wstask.open_store()
        except wstask.TaskError as e:
            die(str(e))
        try:
            agents = wsagent.view(store, cfg=cfg)
            tasks = store.tasks(include_done=False)
            for t in tasks:
                t["server"] = wstask.server_state(t)
            inbox = wsinbox.build(env, agents, tasks, store.seen_keys("inbox:"))
        finally:
            store.close()
    if args.json:
        print(json.dumps(inbox, indent=2))
    else:
        print(wsinbox.render(inbox, C))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    raw = sys.argv[1:] if argv is None else argv
    # Before argparse and before anything else: a hook must exit 0 whatever
    # it was handed, and as fast as possible (`wshook.py` is faster still).
    if raw[:1] == ["hook"]:
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import wsagent
        return wsagent.hook_main(raw[1:])
    args = build_parser().parse_args(argv)
    C.setup({"always": True, "never": False}.get(args.color))
    init_colors()

    if args.cmd == "config":
        return cmd_config(args)
    if args.cmd == "daemon":
        return cmd_daemon(args)

    global _SIZE_CACHE_TTL, _REPO_SCAN_TTL, _UNSEEN_TTL, _state_ignore_file
    if args.refresh:
        _SIZE_CACHE_TTL = 0
        _REPO_SCAN_TTL = 0
        _UNSEEN_TTL = 0
        _state_ignore_file = True      # cached history too, not only sizes

    cfg = load_config()
    if args.stale_days is not None:
        cfg["stale_days"] = args.stale_days
    sweep_cache()

    if args.cmd in ("task", "land"):
        return cmd_task(args, cfg)
    if args.cmd == "agent" and getattr(args, "agent_cmd", None):
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import wsagent
        wsagent.bind(sys.modules[__name__])
        return wsagent.run_cli(args, cfg)
    if args.cmd == "hooks":
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import wshooks
        return wshooks.run_cli(args)
    if args.cmd == "inbox":
        return cmd_inbox(args, cfg)
    if args.cmd == "unlock":
        return cmd_unlock(args)
    if args.cmd == "prune":
        return cmd_prune(args)
    if args.cmd == "ports":
        return cmd_ports(args, cfg)
    if args.cmd == "disk":
        return cmd_disk(args)
    if args.cmd == "stop":
        return cmd_stop(args, cfg)
    # Only for folders you named: a sweep that fetched every repo it knows
    # would turn a five-second question into a minute of network.
    if args.cmd == "reap" and getattr(args, "path", None) \
            and (getattr(args, "fetch", False) or cfg.get("fetch_before_review")):
        seen = []
        for p in args.path:
            cd = common_dir(os.path.expanduser(p))
            if cd and cd not in seen:
                seen.append(cd)
                fetch_quietly(cd)

    roots = [] if args.here else (cfg.get("roots") or [])
    # `push` moves commits, not bytes: measuring a hundred gigabytes to send
    # six commits is ninety seconds spent on a number nobody asked for.
    needs_size = args.cmd in ("size", "clean", "reap") or args.size \
        or (args.cmd == "agent" and not getattr(args, "no_size", False))
    # `reap` removes whole worktrees, so it only needs each total — not the
    # per-path ignored breakdown, which is the expensive half of measuring.
    detail = args.cmd in ("clean", "size", "agent")

    # How many bars this run will draw, declared before the first one starts so
    # that a bar which empties can say what it is making room for. Reading is
    # always one; measuring is a second when disk is wanted; the work itself is
    # a third, and only when it is actually going to happen.
    steps = 1 + int(needs_size) + int(args.cmd == "reap") + int(args.cmd in ("reap", "clean", "push")
                                      and getattr(args, "yes", False))
    set_progress(args.progress, steps)

    try:
        wts = gather(cfg, roots, sizes=needs_size, detail=detail,
                     paths=getattr(args, "path", None))
    except NotConfigured as e:
        # A client drawing a window gets a state it can render and act on; a
        # person at a prompt gets the sentence and the command, which is the
        # right next move in a terminal and useless in a window.
        if args.cmd == "agent":
            return cmd_unconfigured()
        die(str(e))
    except OSError as e:
        die(f"scan refused: {e}")

    # A partial measure: the client already holds every other size, and a
    # full pass would re-walk all of them to learn one new worktree's.
    if args.cmd == "agent" and getattr(args, "measure", None):
        wanted = {os.path.realpath(os.path.expanduser(p)) for p in args.measure}
        picked = [w for w in wts if os.path.realpath(w.path) in wanted]
        with futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda w: measure(w, True), picked))
        save_size_cache()
        args.measured_paths = [w.path for w in picked]

    if args.repo:
        pats = [r.lower() for r in args.repo]
        wts = [w for w in wts if any(pat in w.repo.lower() for pat in pats)]

    visible = wts if (args.all or args.cmd in ("reap", "clean", "size", "doctor",
                                               "agent", "push")) \
        else [w for w in wts if w.status not in HIDDEN_BY_DEFAULT]

    # Every verb that carries a plan or emits its own JSON envelope prints that instead of the census.
    if args.json and args.cmd not in ("reap", "clean", "push", "agent"):
        payload = [dict(asdict(w), dirty=w.dirty, meaning=MEANING.get(w.status, ""))
                   for w in visible]
        print(json.dumps(payload, indent=2))
        return 0

    if args.cmd == "size":
        render_size(visible, detailed=detail)
        return 0
    if args.cmd == "agent":
        return cmd_agent(visible, args)
    if args.cmd == "doctor":
        return cmd_doctor(wts)
    if args.cmd == "push":
        return cmd_push(wts, args)
    if args.cmd == "reap":
        return cmd_reap(wts, args)
    if args.cmd == "clean":
        return cmd_clean(visible, args)

    multi = len({w.repo for w in wts}) > 1
    render_table(visible, show_size=args.size, multi_repo=multi)
    hidden = [w for w in wts if w.status in HIDDEN_BY_DEFAULT]
    if hidden and not args.all:
        # Counted by kind, and only the reapable half gets the verb.
        #
        # This read "24 finished or empty hidden — `ws reap` to
        # remove". Nineteen of the twenty-four were `trunk`: the repos'
        # own main checkouts, which are neither finished nor empty and which
        # git refuses to remove for ever. Measured against it, `reap` removed
        # 0 of the 24. The count, the category and the advice were each wrong.
        by = Counter(w.status for w in hidden)
        trunk_n = by.get(TRUNK, 0)
        done_n = len(hidden) - trunk_n
        parts = []
        if done_n:
            parts.append(f"{done_n} finished or empty")
        if trunk_n:
            parts.append(f"{trunk_n} main checkout{'s' if trunk_n != 1 else ''}")
        line = f"{' and '.join(parts)} hidden — --all to show"
        if done_n:
            line += ", `ws reap` to remove the finished ones"
        print(f"{C.dim}{line}{C.off}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except BrokenPipeError:
        os._exit(0)
