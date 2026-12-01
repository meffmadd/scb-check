"""Build the proposer image and fetch the ast-grep documentation.

The build context is assembled under `autoresearch/out/proposers-build/`:

- `scb-check.tar`: `git archive` of the pinned scb-check commit;
- `autoresearch/`: the preflight tool and the scorer modules it imports
  (`IMAGE_MODULES`) with `config.toml`, and nothing else: no corpus, split
  or role code, which would name the hidden clean projects;
- `scb-check.toml`: only the excludes of the configuration the train store
  was built with (its comments name benchmark runs), so preflight analyses
  training code as the stores do;
- `Dockerfile`.

The image compiles all Python to sourceless bytecode; see the Dockerfile.

The documentation is the Markdown of ast-grep's website (`website/guide/`
and `website/reference/`) at a pinned commit, kept under
`autoresearch/out/proposers-docs/ast-grep/` and uploaded at every sync.
Only `.md` files with plain relative names are extracted from the download.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path
from pathlib import PurePosixPath

from autoresearch.proposers.sandbox import host_environment
from autoresearch.proposers.settings import ProposerSettings
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.store import Store
from scb_check.config import load_config

PACKAGE = Path(__file__).resolve().parent
DOCKERFILE = PACKAGE / "image" / "Dockerfile"
POLICY = PACKAGE / "policy.yaml"
DEFAULT_BUILD = Path("autoresearch/out/proposers-build")
DEFAULT_DOCS = Path("autoresearch/out/proposers-docs")
_DOCS_URL = (
    "https://codeload.github.com/ast-grep/ast-grep.github.io/tar.gz/{commit}"
)
_DOCS_SECTIONS = ("website/guide/", "website/reference/")
IMAGE_MODULES = (
    "__init__.py",
    "config.toml",
    "scorer/__init__.py",
    "scorer/astgrep.py",
    "scorer/candidates.py",
    "scorer/locality.py",
    "scorer/manifests.py",
    "scorer/rates.py",
    "scorer/scoring.py",
    "scorer/settings.py",
    "scorer/store.py",
    "scorer/submissions.py",
    "scorer/trend.py",
    "proposers/__init__.py",
    "proposers/layout.py",
    "proposers/preflight.py",
)


def docs_dir(root: Path, settings: ProposerSettings) -> Path:
    """Where the documentation of the pinned commit lives."""
    return root / settings.ast_grep_docs_commit / "ast-grep"


def fetch_docs(root: Path, settings: ProposerSettings) -> Path:
    """Download and extract the documentation once per pinned commit."""
    target = docs_dir(root, settings)
    if target.is_dir() and any(target.rglob("*.md")):
        return target
    url = _DOCS_URL.format(commit=settings.ast_grep_docs_commit)
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https URL
        data = response.read()
    staging = target.with_name("ast-grep.partial")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for member in archive.getmembers():
            relative = _doc_path(member)
            if relative is None:
                continue
            source = archive.extractfile(member)
            if source is None:
                continue
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source.read())
    if not any(staging.rglob("*.md")):
        raise RuntimeError(f"no documentation found in {url}")
    shutil.rmtree(target, ignore_errors=True)
    staging.rename(target)
    return target


def _doc_path(member: tarfile.TarInfo) -> PurePosixPath | None:
    """The member's path below `website/`, if it is a plain Markdown file there."""
    if not member.isfile() or not member.name.endswith(".md"):
        return None
    parts = PurePosixPath(member.name).parts
    if len(parts) < 3 or any(part in {"", ".", ".."} for part in parts):  # noqa: PLR2004 - root/website/...
        return None
    inner = PurePosixPath(*parts[1:])
    if not any(str(inner).startswith(section) for section in _DOCS_SECTIONS):
        return None
    return PurePosixPath(*inner.parts[1:])


def build_context(
    target: Path, settings: ProposerSettings, data: DataLayout, repo: Path
) -> Path:
    """Assemble the Docker build context under `target` (replaced)."""
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    subprocess.run(  # noqa: S603 - fixed executable, no shell
        [  # noqa: S607 - git from PATH
            "git",
            "-C",
            str(repo),
            "archive",
            "--format=tar",
            "-o",
            str((target / "scb-check.tar").absolute()),
            settings.scb_check_commit,
        ],
        check=True,
        env=host_environment(),
    )
    code = target / "autoresearch"
    for item in IMAGE_MODULES:
        (code / item).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repo / "autoresearch" / item, code / item)
    meta = Store(data.store("train")).read_meta()
    if meta is None:
        raise RuntimeError(f"no train store at {data.store('train')}")
    excludes = load_config(Path(str(meta["config"])), Path.cwd()).exclude
    (target / "scb-check.toml").write_text(
        f"exclude = {json.dumps(list(excludes))}\n", encoding="utf-8"
    )
    shutil.copyfile(DOCKERFILE, target / "Dockerfile")
    return target


def build_image(context: Path, settings: ProposerSettings) -> None:
    """`docker build` the context with the pinned versions."""
    arguments = {
        "CLAUDE_CODE_VERSION": settings.claude_code_version,
        "CLAUDE_CODE_SHA512_ARM64": settings.claude_code_sha512_arm64,
        "CLAUDE_CODE_SHA512_X64": settings.claude_code_sha512_x64,
    }
    command = ["docker", "build", "-t", settings.image_tag]
    for key, value in arguments.items():
        command += ["--build-arg", f"{key}={value}"]
    subprocess.run(  # noqa: S603 - fixed executable, no shell
        [*command, str(context)], check=True, env=host_environment()
    )
