import io
import tarfile

import pytest

from pmarb.source import Directory, GitHub, Snapshot, archive_files, branch_commit, open_source

SHA = "a" * 40


def packet(text: str) -> bytes:
    data = text.encode()
    return f"{len(data) + 4:04x}".encode() + data


def advertisement(*refs: tuple[str, str]) -> bytes:
    lines = [packet("# service=git-upload-pack\n"), b"0000"]
    for n, (sha, ref) in enumerate(refs):
        lines.append(packet(f"{sha} {ref}" + ("\0multi_ack side-band symref=HEAD:refs/heads/main\n" if n == 0 else "\n")))
    return b"".join(lines) + b"0000"


def test_the_branch_commit_comes_from_the_ref_advertisement():
    ad = advertisement(("1" * 40, "HEAD"), ("2" * 40, "refs/heads/main"), (SHA, "refs/heads/registry"),
                       ("3" * 40, "refs/heads/registry-old"))
    assert branch_commit(ad, "registry") == SHA
    with pytest.raises(ValueError, match="branch missing not found"):
        branch_commit(ad, "missing")
    with pytest.raises(ValueError, match="malformed"):
        branch_commit(b"00ffshort", "registry")


def archive(files: dict[str, bytes], top: str = f"repo-{SHA}") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path, data in files.items():
            info = tarfile.TarInfo(f"{top}/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo(f"{top}/strategies/link.json")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    return buffer.getvalue()


def test_only_registry_files_are_taken_from_an_archive():
    files = archive_files(archive({
        "strategies/opt1.json": b"{}", "trials/opt1-w3.json": b"{}", "log.jsonl": b"", "README.md": b"hi",
        "strategies/nested/x.json": b"{}", "pmarb/registry.py": b"code", "strategies/notes.txt": b"",
    }))
    assert sorted(files) == ["log.jsonl", "strategies/opt1.json", "trials/opt1-w3.json"]


class Opener:
    def __init__(self, responses):
        self.responses, self.urls = responses, []

    def open(self, request, timeout):
        self.urls.append(request.full_url)
        return io.BytesIO(self.responses[request.full_url])


def test_a_github_branch_is_read_at_one_commit_without_the_api():
    ad_url = "https://github.com/o/r.git/info/refs?service=git-upload-pack"
    tar_url = f"https://codeload.github.com/o/r/tar.gz/{SHA}"
    opener = Opener({ad_url: advertisement((SHA, "refs/heads/registry")),
                     tar_url: archive({"strategies/opt1.json": b'{"id": "opt1"}'})})
    source = open_source("github:o/r#registry")
    source.opener = opener
    assert isinstance(source, GitHub) and str(source) == "github:o/r#registry"
    snapshot = source.fetch(source.head())
    assert snapshot == Snapshot(SHA, {"strategies/opt1.json": '{"id": "opt1"}'})
    assert opener.urls == [ad_url, tar_url]
    with pytest.raises(ValueError, match="full commit"):
        source.fetch("registry")


def test_a_directory_registry_changes_commit_when_its_files_change(tmp_path):
    (tmp_path / "strategies").mkdir()
    (tmp_path / "strategies" / "opt1.json").write_text("{}")
    (tmp_path / "notes.md").write_text("ignored")
    source = open_source(str(tmp_path))
    assert isinstance(source, Directory)
    first = source.fetch(source.head())
    assert first.files == {"strategies/opt1.json": "{}"} and first.commit.startswith("dir:")
    (tmp_path / "strategies" / "opt1.json").write_text('{"changed": true}')
    assert source.head() != first.commit
    assert Snapshot.from_json(first.to_json()) == first
    with pytest.raises(ValueError, match="github:OWNER/REPO#BRANCH"):
        open_source("github:just-a-name")
