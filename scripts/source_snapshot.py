"""Local source identity: HEAD plus a fingerprint of the bytes actually on disk."""
import hashlib
import os
from pathlib import Path
import subprocess


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True
    ).stdout


def snapshot(repo):
    root = Path(git(repo, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    head = git(root, "rev-parse", "HEAD").decode().strip()
    diff = git(root, "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD", "--")
    tracked = [entry.split(b" ", 1) for entry in git(root, "ls-files", "-v", "-z").split(b"\0") if entry]
    hidden = any(tag == b"S" or tag.islower() for tag, _ in tracked)
    untracked = {p for p in git(root, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0") if p}
    digest = hashlib.sha256(b"worktree-v2\0" + head.encode())
    tree = {}
    for entry in git(root, "ls-tree", "-r", "-z", "HEAD").split(b"\0"):
        if entry:
            metadata, name = entry.split(b"\t", 1)
            mode, _, oid = metadata.split()
            tree[name] = (mode, oid.decode())
    object_format = git(root, "rev-parse", "--show-object-format").decode().strip()
    dirty = bool(diff or untracked or hidden)
    # Git diff can hide edits through index flags or clean filters; hash actual bytes.
    for raw in sorted({p for _, p in tracked} | untracked):
        path = root / os.fsdecode(raw)
        digest.update(b"\0" + raw + b"\0")
        if path.is_symlink():
            target = os.fsencode(os.readlink(path))
            digest.update(b"symlink\0" + hashlib.sha256(target).digest())
            blob = hashlib.new(object_format, f"blob {len(target)}\0".encode() + target).hexdigest()
            dirty |= tree.get(raw) != (b"120000", blob)
        elif not path.exists():
            digest.update(b"missing\0")
        else:
            if not path.is_file():
                raise ValueError("Source contains a submodule or non-regular file; inspect it separately")
            digest.update(b"file\0" + str(path.stat().st_mode & 0o111).encode() + b"\0")
            content = hashlib.sha256()
            blob = hashlib.new(object_format, f"blob {path.stat().st_size}\0".encode())
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    content.update(chunk)
                    blob.update(chunk)
            digest.update(content.digest())
            mode = b"100755" if path.stat().st_mode & 0o111 else b"100644"
            dirty |= tree.get(raw) != (mode, blob.hexdigest())
    return {"repository": str(root), "head": head, "fingerprint": digest.hexdigest(),
            "dirty": dirty}
