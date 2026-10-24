"""The prose gate over tracked markdown.

Two rules, from the family's DOC-STANDARD writing rules: no banned
characters and no banned words in any tracked markdown. The banned sets
are CONFIG (`prose.banned_words`, `prose.banned_chars` in the
manifest); a doc that must NAME them cites those keys, never the words.
The `prose.skip_patterns` list exempts rule-citation lines.

Generic plumbing adds optional scope/marker filtering and a prose.filter hook:

- `prose.scope` (array of globs, default empty): when non-empty, file is
  in scope only if its repo-relative path matches any glob.
- `prose.marker` (string, default empty): when non-empty, file is in
  scope only if the marker appears in its first 10 lines.
- Both set means AND. Empty means all tracked files (current behavior).
- `hooks = [{ tag = "prose.filter" }]` declares the closed tag; handler
  signature `def handler(files: list[Path], config: Config) -> list[Path] | None`
  receives the post-scope list and may return a replacement list.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path

from .config import Config, ConfigError


@dataclass(frozen=True)
class ProseFinding:
    """One finding: file, line, and the rule name (never the raw content)."""

    file: str
    line: int
    rule: str

    def __str__(self) -> str:
        return f"{self.file}:{self.line}: <{self.rule}>"


def _skip_match(line: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(p, line) for p in patterns)


def word_hits(line: str, words: tuple[str, ...]) -> list[str]:
    """The banned words the line carries, matched on word boundaries."""
    lower = line.lower()
    return [w for w in words if re.search(rf"\b{re.escape(w)}\b", lower)]


def char_hits(line: str, chars: str) -> list[str]:
    """The banned characters the line carries."""
    return [c for c in chars if c in line]


def tracked_files(root: Path, config: Config | None = None) -> list[Path]:
    """Every tracked markdown file under root's git worktree.

    `git ls-files` is the truth (a generated or untracked file is the
    author's business until it is committed). Without git, every
    `.md` under root counts, so the gate still bites in a bare tree.
    """
    import subprocess

    try:
        out = subprocess.run(
            ["git", "ls-files", "*.md"],
            cwd=root, capture_output=True, text=True, check=True,
        ).stdout.splitlines()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return sorted(root.rglob("*.md"))
    files = [root / line.strip() for line in out if line.strip()]
    return sorted(p for p in files if p.is_file())


def _in_scope_relpath(rel: str, scope: tuple[str, ...]) -> bool:
    """True when rel matches any glob in scope; empty scope means every file."""
    if not scope:
        return True
    from pathlib import PurePosixPath
    return any(PurePosixPath(rel).match(g) for g in scope)


def _has_marker_content(text: str, marker: str) -> bool:
    if not marker:
        return True
    lines = text.splitlines()[:10]
    return any(marker in line for line in lines)


def _apply_scope_and_marker(root: Path, files: list[Path], cfg: Config) -> tuple[list[Path], int]:
    scope = getattr(cfg, "prose_scope", ())
    marker = getattr(cfg, "prose_marker", "")
    # also accept prose.scope / prose.marker legacy (doc-policy toml uses prose table)
    if not scope and hasattr(cfg, "prose_scope"):
        scope = cfg.prose_scope
    if not marker and hasattr(cfg, "prose_marker"):
        marker = cfg.prose_marker
    if not scope and not marker:
        return files, 0
    kept: list[Path] = []
    for p in files:
        try:
            rel = str(p.relative_to(root))
        except ValueError:
            rel = p.name
        if not _in_scope_relpath(rel, scope):
            continue
        if marker:
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except (OSError, UnicodeDecodeError):
                continue
            if not _has_marker_content(text, marker):
                continue
        kept.append(p)
    return kept, len(files) - len(kept)


def _apply_hook(root: Path, files: list[Path], cfg: Config) -> tuple[list[Path], int]:
    tags = getattr(cfg, "hook_tags", ())
    if "prose.filter" not in tags:
        return files, 0
    try:
        from .hooks import Hooks
    except ImportError:
        return files, 0
    hooks = Hooks(tags, name="docpol")
    overlay = root / "overlays" / "hooks.py"
    if overlay.is_file():
        try:
            import importlib.util
            import sys
            spec = importlib.util.spec_from_file_location("docpol_overlay_hooks", overlay)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = mod
                spec.loader.exec_module(mod)  # type: ignore[union-attr]
                if hasattr(mod, "register_hooks"):
                    mod.register_hooks(hooks)
        except Exception:
            pass
    before = len(files)
    cur = list(files)
    for fn in hooks.registrations("prose.filter"):
        try:
            result = fn(cur, cfg)
        except Exception:
            continue
        if result is not None:
            try:
                cur = list(result)
            except Exception:
                pass
    return cur, before - len(cur) if len(cur) < before else 0


def check(root: Path, config: Config, files: list[Path] | None = None) -> list[ProseFinding]:
    """Read-only prose gate over the given (or tracked) markdown files."""
    files = files if files is not None else tracked_files(root)
    files, _excluded_scope = _apply_scope_and_marker(root, files, config)
    if _excluded_scope:
        print(f"prose: {_excluded_scope} files excluded by scope/marker")
    files, _excluded_hook = _apply_hook(root, files, config)
    if _excluded_hook:
        print(f"prose: {_excluded_hook} files excluded by hook")
    findings: list[ProseFinding] = []
    skip = config.prose_skip_patterns
    words = config.prose_banned
    chars = config.prose_chars_banned
    for path in files:
        rel_name = path.name
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"{rel_name}: unreadable: {exc}") from exc
        for lineno, line in enumerate(text.splitlines(), 1):
            if _skip_match(line, skip):
                continue
            for word in word_hits(line, words):
                findings.append(ProseFinding(rel_name, lineno, word))
            if char_hits(line, chars):
                findings.append(ProseFinding(rel_name, lineno, "banned-chars"))
    return findings


def glob_scope(root: Path, pattern: str) -> list[Path]:
    """Files matching a guard-style glob under root (no recursion past root)."""
    return [p for p in root.glob(pattern) if p.is_file()]


__all__ = ["ProseFinding", "check", "tracked_files", "word_hits", "char_hits", "fnmatch"]
