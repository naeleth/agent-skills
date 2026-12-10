"""Install the reviewed skill trees from this catalog. No skill scripts are executed."""

import argparse
import collections
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tarfile
import tempfile
from urllib.request import urlopen


REPO = Path(__file__).resolve().parent.parent
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
GITHUB_SOURCE = re.compile(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+")
COMMIT = re.compile(r"[0-9a-f]{40}")
NOTICE = re.compile(r"(LICENSE|NOTICE|COPYING)([.][a-zA-Z0-9_-]+)?", re.I)


def safe_parts(path):
    parts = PurePosixPath(path).parts
    if not parts or any(part in ("/", "..") or ":" in part or "\\" in part for part in parts):
        raise ValueError(f"Unsafe archive path: {path!r}")
    return parts


def excluded(parts):
    return "__pycache__" in parts or parts[-1].endswith((".pyc", ".pyo"))


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def tree_sha256(root):
    files = sorted((p for p in root.rglob("*") if p.is_file()), key=lambda p: p.relative_to(root).as_posix())
    digest = hashlib.sha256()
    for path in files:
        digest.update(f"{path.relative_to(root).as_posix()}\0{sha256(path)}\n".encode("utf-8"))
    return digest.hexdigest()


def download_archive(source, commit, destination):
    print(f"Fetching {source} at {commit[:12]} …", flush=True)
    with urlopen(f"https://codeload.github.com/{source}/tar.gz/{commit}", timeout=60) as response:
        with destination.open("wb") as archive:
            shutil.copyfileobj(response, archive)


def extract_source(archive_path, source, commit, selected, notices, stage):
    source_name = source.split("/")[1]
    expected_root = f"{source_name}-{commit}"
    paths = {safe_parts(entry["skillPath"])[:-1]: name for name, entry in selected.items()}
    with tarfile.open(archive_path, "r|gz") as archive:
        for member in archive:
            root, *parts = safe_parts(member.name)
            if root.lower() != expected_root.lower():
                raise ValueError(f"Archive for {source} has unexpected root {root!r}")
            if not parts or member.isdir() or excluded(parts):
                continue
            out = None
            if len(parts) == 1 and parts[0] in notices:
                out = stage / "notices" / source / parts[0]
            for depth in range(len(parts) - 1, 0, -1):
                name = paths.get(tuple(parts[:depth]))
                if name:
                    out = stage / "skills" / name / Path(*parts[depth:])
                    break
            if out is None:
                continue
            if not member.isfile():
                raise ValueError(f"Expected a regular archive file: {member.name}")
            out.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as stream, out.open("xb") as target:
                shutil.copyfileobj(stream, target)
            out.chmod(0o755 if member.mode & 0o111 else 0o644)


def copy_vendor(source, selected, notices, stage):
    upstream = REPO / "vendor" / source
    for name, entry in selected.items():
        folder = upstream.joinpath(*safe_parts(entry["skillPath"])[:-1])
        shutil.copytree(folder, stage / "skills" / name)
    for notice in notices:
        out = stage / "notices" / source / notice
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(upstream / notice, out)


def load_lock():
    lock = json.loads((REPO / "skills-lock.json").read_text(encoding="utf-8"))
    for name, entry in lock["skills"].items():
        if (not SKILL_NAME.fullmatch(name) or not GITHUB_SOURCE.fullmatch(entry["source"])
                or not COMMIT.fullmatch(entry["commit"])
                or len(safe_parts(entry["skillPath"])) < 2
                or not entry["skillPath"].endswith("/SKILL.md")):
            raise ValueError(f"Invalid lock entry: {name}")
        source = lock["sources"][entry["source"]]
        if source["distribution"] not in ("vendored", "pinned-reference") or any(
            not NOTICE.fullmatch(name) for name in source["notices"]
        ):
            raise ValueError(f"Invalid source metadata: {entry['source']}")
    return lock


def install(project, offline):
    if not project.is_dir():
        raise ValueError(f"Project directory does not exist: {project}")
    lock = load_lock()
    agents = project / ".agents"
    skills = agents / "skills"
    licenses = agents / "skill-licenses"
    if any(p.is_symlink() for p in (agents, skills, licenses)):
        raise ValueError("The target .agents, skills, and skill-licenses directories must be local directories.")

    # Leave preexisting skills in place, including local customizations.
    selected_by_source = collections.defaultdict(dict)
    kept = 0
    for name, entry in lock["skills"].items():
        target = skills / name
        if target.exists() or target.is_symlink():
            if not (target / "SKILL.md").is_file():
                raise ValueError(f"Existing path has no readable SKILL.md: {target}")
            kept += 1
        else:
            selected_by_source[(entry["source"], entry["commit"])][name] = entry

    if not selected_by_source:
        print(f"Installed 0, kept {kept} existing skills in {skills}")
        return

    agents.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".agent-skills-", dir=agents) as tmp:
        stage = Path(tmp)
        for (source, commit), selected in sorted(selected_by_source.items()):
            policy = lock["sources"][source]
            notices = policy["notices"]
            if policy["distribution"] == "vendored":
                copy_vendor(source, selected, notices, stage)
            else:
                archive = (offline or stage) / f"{commit}.tar.gz"
                if offline is None:
                    download_archive(source, commit, archive)
                extract_source(archive, source, commit, selected, notices, stage)
                if offline is None:
                    archive.unlink()
            for name, entry in selected.items():
                folder = stage / "skills" / name
                if not (folder / "SKILL.md").is_file() or tree_sha256(folder) != entry["treeSha256"]:
                    raise ValueError(f"Skill files do not match the locked source: {name}")
            for notice, digest in notices.items():
                staged = stage / "notices" / source / notice
                if sha256(staged) != digest:
                    raise ValueError(f"Unexpected license/notice contents for {source}/{notice}")
                dest = licenses / source / commit / notice
                if dest.exists() and sha256(dest) != digest:
                    raise ValueError(f"Existing license/notice differs: {dest}")

        skills.mkdir(exist_ok=True)
        for source, commit in selected_by_source:
            for notice in lock["sources"][source]["notices"]:
                dest = licenses / source / commit / notice
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    with (stage / "notices" / source / notice).open("rb") as upstream, dest.open("xb") as output:
                        shutil.copyfileobj(upstream, output)
        installed = 0
        for folder in sorted((stage / "skills").iterdir()):
            target = skills / folder.name
            if target.exists() or target.is_symlink():
                raise ValueError(f"Skill appeared during install; retry to reconcile: {target}")
            folder.rename(target)
            installed += 1
    print(f"Installed {installed}, kept {kept} existing skills in {skills}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", nargs="?", type=Path, default=Path.cwd(), help="Target project (default: current directory)")
    parser.add_argument("--archive-dir", type=Path, help="Use predownloaded <commit>.tar.gz archives instead of fetching GitHub")
    args = parser.parse_args()
    try:
        install(args.project.resolve(), args.archive_dir.resolve() if args.archive_dir else None)
    except (OSError, ValueError, tarfile.TarError) as error:
        print(f"Setup failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
