from __future__ import annotations

import abc
import dataclasses
import os
import re

from . import t

# Matches 40-hex SHA-1 or 64-hex SHA-256 Git object IDs.
_HEX_OID_RE = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
_REMOTE_SECTION_RE = re.compile(r'^\[remote\s+"([^"]+)"\](?:\s*[#;].*)?$', re.IGNORECASE)
_GITHUB_URL_PATTERNS = (
    re.compile(r"^git@github\.([\w.-]+):([\w-]+)/([\w.-]+?)(?:\.git)?$"),
    re.compile(r"^https://github\.([\w.-]+)/([\w-]+)/([\w.-]+?)(?:\.git|/)?$"),
)
_KNOWN_URL_SCHEMES = ("https://", "http://", "git@", "ssh://", "git://", "file://", "/", ".")


class GitDirs(t.NamedTuple):
    """Resolved `.git` directory and shared `commondir` (identical outside linked worktrees)."""

    gitDir: str
    commonDir: str


def _gitDirsIn(directory: str) -> GitDirs | None:
    """Return `GitDirs(gitDir, commonDir)` if `directory` itself is a Git root or worktree, else `None`."""
    dotGit = os.path.join(directory, ".git")
    gitDir: str | None = None
    if os.path.isdir(dotGit):
        gitDir = dotGit
    elif os.path.isfile(dotGit):
        try:
            with open(dotGit, encoding="utf-8", errors="replace") as fh:
                firstLine = fh.readline().strip()
            if firstLine.startswith("gitdir:"):
                rawTarget = firstLine[7:].strip()
                candidate = os.path.normpath(os.path.join(directory, rawTarget))
                if os.path.isdir(candidate):
                    gitDir = candidate
        except OSError:
            pass
    if gitDir is None:
        return None
    commonDir = gitDir
    commonDirFile = os.path.join(gitDir, "commondir")
    if os.path.isfile(commonDirFile):
        try:
            with open(commonDirFile, encoding="utf-8", errors="replace") as fh:
                relCommon = fh.readline().strip()
            if relCommon:
                commonDir = os.path.normpath(os.path.join(gitDir, relCommon))
        except OSError:
            pass
    return GitDirs(gitDir, commonDir)


def findGitDirs(startDir: str) -> GitDirs | None:
    """
    Walk upward from `startDir` looking for a `.git` directory or gitdir pointer file.
    Returns `GitDirs(gitDir, commonDir)` if inside a Git repo, otherwise `None`.
    """
    cur = os.path.abspath(startDir)
    while True:
        dirs = _gitDirsIn(cur)
        if dirs is not None:
            return dirs
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def findHgDir(startDir: str) -> str | None:
    """Walk upward from `startDir` looking for a `.hg` directory."""
    cur = os.path.abspath(startDir)
    while True:
        dotHg = os.path.join(cur, ".hg")
        if os.path.isdir(dotHg):
            return dotHg
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _readLooseRef(gitDir: str, commonDir: str, refName: str) -> str | None:
    relParts = refName.split("/")
    for base in (gitDir, commonDir) if commonDir != gitDir else (gitDir,):
        refPath = os.path.join(base, *relParts)
        if os.path.isfile(refPath):
            try:
                with open(refPath, encoding="utf-8", errors="replace") as fh:
                    return fh.readline().strip()
            except OSError:
                return None
    return None


def _readPackedRef(gitDir: str, commonDir: str, refName: str) -> str | None:
    for base in (commonDir, gitDir) if commonDir != gitDir else (commonDir,):
        packedPath = os.path.join(base, "packed-refs")
        if os.path.isfile(packedPath):
            try:
                with open(packedPath, encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        # Skip packed-refs `#` header/comment lines and `^` peeled-tag OIDs.
                        if not line or line[0] in ("#", "^"):
                            continue
                        oid, sep, name = line.strip().partition(" ")
                        if sep and name == refName and _HEX_OID_RE.match(oid):
                            return oid
            except OSError:
                continue
    return None


def getGitHeadRevision(startDir: str, *, dirs: GitDirs | None = None) -> str | None:
    """
    Resolve the Git `HEAD` commit hash for `startDir` directly from `.git` files when possible,
    falling back to `git rev-parse HEAD` only for unusual storage backends (e.g. reftables).
    """
    if dirs is None:
        dirs = findGitDirs(startDir)
    if dirs is None:
        return None
    gitDir, commonDir = dirs

    headPath = os.path.join(gitDir, "HEAD")
    try:
        with open(headPath, encoding="utf-8", errors="replace") as fh:
            target = fh.readline().strip()
    except OSError:
        target = ""

    # Follow symbolic refs (normally 1 hop: HEAD -> refs/heads/<branch>); cap at 8 hops to guard cycles.
    for _ in range(8):
        if not target:
            break
        if _HEX_OID_RE.match(target):
            return target
        if not target.startswith("ref:"):
            break
        refName = target[4:].strip()
        loose = _readLooseRef(gitDir, commonDir, refName)
        if loose is not None:
            target = loose
            continue
        packed = _readPackedRef(gitDir, commonDir, refName)
        if packed is not None:
            return packed
        break

    # Lazy-imported so normal builds inside Git repos never spawn or import `subprocess`.
    import subprocess  # noqa: PLC0415

    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                stderr=subprocess.DEVNULL,
                cwd=startDir,
            )
            .decode(encoding="utf-8")
            .strip()
            or None
        )
    except (subprocess.CalledProcessError, OSError):
        return None


def getVcsRevision(startDir: str) -> str | None:
    """Return the current Git or Mercurial revision for `startDir`, or `None` if not in a repo."""
    cur = os.path.abspath(startDir)
    while True:
        gitDirs = _gitDirsIn(cur)
        if gitDirs is not None:
            return getGitHeadRevision(startDir, dirs=gitDirs)
        if os.path.isdir(os.path.join(cur, ".hg")):
            import subprocess  # noqa: PLC0415

            try:
                return (
                    subprocess.check_output(
                        ["hg", "parent", "--temp={node}"],
                        stderr=subprocess.DEVNULL,
                        cwd=startDir,
                    )
                    .decode(encoding="utf-8")
                    .strip()
                    or None
                )
            except (subprocess.CalledProcessError, OSError):
                return None
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _gitRemotesViaSubprocess(startDir: str) -> dict[str, list[str]] | None:
    import subprocess  # noqa: PLC0415

    try:
        output = subprocess.check_output(
            ["git", "remote", "-v"],
            stderr=subprocess.DEVNULL,
            cwd=startDir,
        ).decode(encoding="utf-8")
    except (subprocess.CalledProcessError, OSError):
        return None
    remotes: dict[str, list[str]] = {}
    for line in output.splitlines():
        name, sep, rest = line.partition("\t")
        if not sep:
            continue
        url = rest.rsplit(" ", 1)[0]
        urls = remotes.setdefault(name, [])
        if url not in urls:
            urls.append(url)
    return remotes


def getGitRemoteUrls(startDir: str, *, dirs: GitDirs | None = None) -> dict[str, list[str]] | None:
    """
    Read configured Git remote URLs for `startDir` directly from `.git/config` when possible,
    falling back to `git remote -v` if the config uses includes, URL rewrites, or quoted/commented URLs.
    """
    if dirs is None:
        dirs = findGitDirs(startDir)
    if dirs is None:
        return None
    _, commonDir = dirs

    configPath = os.path.join(commonDir, "config")
    try:
        with open(configPath, encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except OSError:
        return _gitRemotesViaSubprocess(startDir)

    lowered = content.lower()
    if "[include" in lowered or "insteadof" in lowered:
        return _gitRemotesViaSubprocess(startDir)

    remotes: dict[str, list[str]] = {}
    currentRemote: str | None = None
    for rawLine in content.splitlines():
        line = rawLine.strip()
        if not line or line[0] in ("#", ";"):
            continue
        if line[0] == "[":
            match = _REMOTE_SECTION_RE.match(line)
            currentRemote = match.group(1) if match else None
            continue
        if currentRemote is not None:
            key, sep, val = line.partition("=")
            if sep and key.strip().lower() == "url":
                url = val.strip()
                if any(ch in url for ch in ('"', "#", ";", "\\")):
                    return _gitRemotesViaSubprocess(startDir)
                if url:
                    remotes.setdefault(currentRemote, []).append(url)
    return remotes


def parseGithubRepositoryUrl(url: str) -> GithubRepository | None:
    """Parse a GitHub remote URL into a `GithubRepository`, or `None` if it does not match."""
    for pattern in _GITHUB_URL_PATTERNS:
        match = pattern.match(url)
        if match:
            ns, user, repo = match.groups()
            if repo in (".", ".."):
                return None
            return GithubRepository(ns, user, repo)
    return None


def getGithubRepositoryFromGitDir(startDir: str) -> GithubRepository | None:
    """Detect a `GithubRepository` from the `origin` remote of the Git repo containing `startDir`."""
    dirs = findGitDirs(startDir)
    if dirs is None:
        return None
    remotes = getGitRemoteUrls(startDir, dirs=dirs)
    if not remotes:
        return None
    originUrls = remotes.get("origin", [])
    for url in originUrls:
        repo = parseGithubRepositoryUrl(url)
        if repo is not None:
            return repo
    # If an origin URL looks like a custom insteadOf alias (e.g. from ~/.gitconfig),
    # fall back to `git remote -v` so git resolves global URL rewrites.
    if any(not url.startswith(_KNOWN_URL_SCHEMES) for url in originUrls):
        resolved = _gitRemotesViaSubprocess(startDir)
        if resolved:
            for url in resolved.get("origin", []):
                repo = parseGithubRepositoryUrl(url)
                if repo is not None:
                    return repo
    return None


@dataclasses.dataclass
class Repository(metaclass=abc.ABCMeta):
    """
    A class for representing spec repositories.
    """

    url: str
    type: str = "unknown"
    name: str | None = None

    @abc.abstractmethod
    def formatIssueUrl(self, id: str | None = None) -> str:
        raise NotImplementedError


class UnknownRepository(Repository):
    def formatIssueUrl(self, id: str | None = None) -> str:
        # Dunno how to format an arbitrary issue url,
        # so give up and just point to the repo.
        del id
        return self.url


class GithubRepository(Repository):
    def __init__(self, ns: str, user: str, repo: str) -> None:
        super().__init__(
            url=f"https://github.{ns}/{user}/{repo}",
            name=f"{user}/{repo}",
            type="github",
        )
        self.ns = ns
        self.user = user
        self.repo = repo
        if ns == "com":
            self.api = "https://api.github.com"
        else:
            self.api = f"https://github.{ns}/api/v3"

    def formatIssueUrl(self, id: str | None = None) -> str:
        if id is None:
            return f"https://github.{self.ns}/{self.user}/{self.repo}/issues/"
        return f"https://github.{self.ns}/{self.user}/{self.repo}/issues/{id}"

    def __str__(self) -> str:
        assert self.name is not None
        return self.name
