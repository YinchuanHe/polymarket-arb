"""Where the strategy registry comes from: a directory, or a branch of a GitHub repository.

The registry is a tree of JSON files kept apart from the code, so that changing it needs no deploy:

    strategies/<id>.json   strategy records (pmarb/registry.py)
    trials/<id>.json       trial manifests (pmarb/promotion.py)
    reports/<id>.json      the recorded assessment of a finished trial
    approvals/<id>.json    an approved capital tier, named after the trial it rests on
    log.jsonl              one line per change, appended by pmarb.pipeline

A snapshot is the whole tree at one commit, so a service always runs a consistent set of records and
can say which commit it runs. A GitHub source reads a public branch over plain HTTPS: the commit from
git's ref advertisement and the tree from GitHub's archive of that commit. Neither uses the rate-limited
API or needs git installed.

    REGISTRY=github:OWNER/REPO#BRANCH   or   REGISTRY=path/to/registry
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.request import ProxyHandler, Request, build_opener

DEFAULT = "github:YinchuanHe/polymarket-arb#registry"
FOLDERS = ("strategies", "trials", "reports", "approvals")
LOG = "log.jsonl"
MAX_FILE = 1_000_000
MAX_TOTAL = 8_000_000
SHA = re.compile(r"[0-9a-f]{40}")
SPEC = re.compile(r"github:([\w.-]+/[\w.-]+)#([\w./-]+)")


def kept(path: str) -> bool:
    """The registry's own files: JSON one level inside its folders, and the log."""
    parts = PurePosixPath(path).parts
    return path == LOG or (len(parts) == 2 and parts[0] in FOLDERS and parts[1].endswith(".json"))


@dataclass(frozen=True)
class Snapshot:
    commit: str  # git commit, or "dir:<digest>" for a directory
    files: dict[str, str]  # registry path -> text

    def folder(self, name: str) -> dict[str, str]:
        """Files of one folder by stem, for example {"opt1": "{...}"} for strategies."""
        return {PurePosixPath(p).stem: t for p, t in sorted(self.files.items()) if PurePosixPath(p).parts[0] == name}

    def to_json(self) -> str:
        return json.dumps({"commit": self.commit, "files": self.files}, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> Snapshot:
        raw = json.loads(text)
        return cls(raw["commit"], {p: t for p, t in raw["files"].items() if kept(p)})


class Directory:
    """A registry in a local directory. Its commit is a digest of its contents."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def __str__(self) -> str:
        return str(self.path)

    def read(self) -> Snapshot:
        if not self.path.is_dir():
            raise ValueError(f"no registry directory at {self.path}")
        files = {}
        for item in sorted(self.path.rglob("*")):
            path = item.relative_to(self.path).as_posix()
            if item.is_file() and kept(path):
                files[path] = item.read_text()
        digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:12]
        return Snapshot(f"dir:{digest}", files)

    def head(self) -> str:
        return self.read().commit

    def fetch(self, commit: str) -> Snapshot:
        snapshot = self.read()
        if snapshot.commit != commit:
            raise ValueError("the registry directory changed while it was read")
        return snapshot


def _packets(data: bytes):
    """Payloads of git pkt-lines; a flush packet yields None."""
    i = 0
    while i + 4 <= len(data):
        size = int(data[i:i + 4], 16)
        if size == 0:
            yield None
            i += 4
            continue
        if size < 4 or i + size > len(data):
            raise ValueError("malformed git ref advertisement")
        yield data[i + 4:i + size]
        i += size


def branch_commit(advertisement: bytes, branch: str) -> str:
    """The commit a branch points at, from git's smart-HTTP ref advertisement."""
    wanted = f"refs/heads/{branch}".encode()
    for packet in _packets(advertisement):
        if not packet or packet.startswith(b"#"):
            continue
        sha, _, ref = packet.split(b"\0")[0].rstrip(b"\n").partition(b" ")
        if ref == wanted and SHA.fullmatch(sha.decode()):
            return sha.decode()
    raise ValueError(f"branch {branch} not found")


def archive_files(data: bytes) -> dict[str, str]:
    """The registry files in a GitHub tar.gz archive, without extracting anything to disk."""
    files, total = {}, 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive:
            top, _, path = member.name.partition("/")
            if not member.isfile() or not kept(path):
                continue
            if member.size > MAX_FILE:
                raise ValueError(f"{path} is larger than {MAX_FILE} bytes")
            total += member.size
            if total > MAX_TOTAL:
                raise ValueError("the registry is too large")
            files[path] = archive.extractfile(member).read().decode()
    return files


class GitHub:
    """A branch of a public GitHub repository."""

    def __init__(self, repo: str, branch: str, opener=None, timeout: float = 20):
        self.repo, self.branch, self.timeout = repo, branch, timeout
        self.opener = opener or build_opener(ProxyHandler())

    def __str__(self) -> str:
        return f"github:{self.repo}#{self.branch}"

    def _get(self, url: str, limit: int) -> bytes:
        with self.opener.open(Request(url, headers={"User-Agent": "pmarb-registry"}), timeout=self.timeout) as response:
            data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError(f"response from {url} is too large")
        return data

    def head(self) -> str:
        url = f"https://github.com/{self.repo}.git/info/refs?service=git-upload-pack"
        return branch_commit(self._get(url, 2_000_000), self.branch)

    def fetch(self, commit: str) -> Snapshot:
        if not SHA.fullmatch(commit):
            raise ValueError("fetch a full commit hash")
        data = self._get(f"https://codeload.github.com/{self.repo}/tar.gz/{commit}", 4 * MAX_TOTAL)
        return Snapshot(commit, archive_files(data))


def open_source(spec: str) -> Directory | GitHub:
    match = SPEC.fullmatch(spec)
    if match:
        return GitHub(*match.groups())
    if spec.startswith("github:"):
        raise ValueError("a GitHub registry looks like github:OWNER/REPO#BRANCH")
    return Directory(Path(spec))
