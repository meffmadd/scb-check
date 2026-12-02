"""The clean corpus: well-reviewed code that rules should rarely flag.

Each project is pinned mechanically to its last non-pre-release whose source
distribution was uploaded to the package index before the cutoff; the
standard library is Python 3.12 at its last patch release before the cutoff.
Only a project's importable packages are kept, as `.py` files, without
tests, documentation, examples or vendored code. Each project gets one of
three roles: `visible` (shown to proposers), `gate` (every round) and `final`
(the final evaluation only).

The standard-library modules form two halves that count as one project each.
When one half has more than twice the other's SLOC, modules move from the
larger half (each move the one that best evens the sizes) until it does not
or no move helps; the moves are recorded.

`assemble` works on already extracted sources and is what the tests cover;
`fetch` downloads and extracts them, and is not tested against the network.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tarfile
import urllib.request
from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion
from packaging.version import Version

from scb_check.config import Config
from scb_check.pipeline import analyze

CUTOFF = "2025-01-01T00:00:00Z"
STDLIB_MINOR = "3.12"
CLEAN_ROLES = ("visible", "gate", "final")
_EXCLUDED_DIRS = frozenset(
    {
        "__pycache__",
        "_vendor",
        "_vendored",
        "doc",
        "docs",
        "example",
        "examples",
        "test",
        "tests",
        "vendor",
        "vendored",
    }
)
_EXCLUDED_FILES = frozenset({"conftest.py"})
_USER_AGENT = "autoresearch-corpus-build"
_PYPI = "https://pypi.org/pypi/{name}/json"
_PYTHON_RELEASES = (
    "https://www.python.org/api/v2/downloads/release/?is_published=true"
)
_PYTHON_FILES = (
    "https://www.python.org/api/v2/downloads/release_file/?release={id}"
)


@dataclass(frozen=True, slots=True)
class CleanProject:
    """A package-index project, its role and its importable packages."""

    name: str
    role: str
    packages: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StdlibHalf:
    """One half of the selected standard-library modules."""

    name: str
    role: str
    modules: tuple[str, ...]


CLEAN_PROJECTS = (
    CleanProject("nox", "visible", ("nox",)),
    CleanProject("attrs", "gate", ("attr", "attrs")),
    CleanProject("rich", "gate", ("rich",)),
    CleanProject("pre-commit", "gate", ("pre_commit",)),
    CleanProject("sqlite-utils", "gate", ("sqlite_utils",)),
    CleanProject("httpx", "final", ("httpx",)),
    CleanProject("urllib3", "final", ("urllib3",)),
    CleanProject("httpie", "final", ("httpie",)),
)
STDLIB_HALVES = (
    StdlibHalf(
        "stdlib-a",
        "gate",
        (
            "dataclasses",
            "pathlib",
            "tomllib",
            "graphlib",
            "contextlib",
            "concurrent.futures",
        ),
    ),
    StdlibHalf(
        "stdlib-b",
        "final",
        (
            "statistics",
            "zoneinfo",
            "enum",
            "functools",
            "importlib.metadata",
            "importlib.resources",
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class Release:
    """A pinned source release and where it came from."""

    version: str
    uploaded: str
    requires_python: str
    url: str
    digest: str
    digest_kind: str


@dataclass(frozen=True, slots=True)
class Sources:
    """Extracted sources: an sdist root per project and the stdlib `Lib/`."""

    projects: Mapping[str, Path]
    releases: Mapping[str, Release]
    lib: Path
    python: Release


def select_release(data: Mapping[str, Any], cutoff: str = CUTOFF) -> Release:
    """The last non-pre-release whose sdist was uploaded before `cutoff`.

    `data` is the package index's JSON for one project. Yanked files and
    versions that do not parse are skipped.
    """
    found = []
    for version, files in data["releases"].items():
        try:
            parsed = Version(version)
        except InvalidVersion:
            continue
        if parsed.is_prerelease or parsed.is_devrelease:
            continue
        found.extend(
            (item["upload_time_iso_8601"], parsed, version, item)
            for item in files
            if item["packagetype"] == "sdist"
            and not item.get("yanked")
            and item["upload_time_iso_8601"] < cutoff
        )
    if not found:
        raise ValueError(f"no source release uploaded before {cutoff}")
    uploaded, _, version, item = max(found, key=lambda entry: entry[:2])
    return Release(
        version=version,
        uploaded=uploaded,
        requires_python=item.get("requires_python") or "",
        url=item["url"],
        digest=item["digests"]["sha256"],
        digest_kind="sha256",
    )


def select_python(
    releases: Sequence[Mapping[str, Any]],
    minor: str = STDLIB_MINOR,
    cutoff: str = CUTOFF,
) -> tuple[str, str, str]:
    """Version, release date and resource id of the last `minor` patch before `cutoff`."""
    pattern = re.compile(rf"^Python {re.escape(minor)}\.(\d+)$")
    found = [
        (item["release_date"], match[0].removeprefix("Python "), item)
        for item in releases
        if (match := pattern.match(item["name"])) is not None
        and not item["pre_release"]
        and item["release_date"] < cutoff
    ]
    if not found:
        raise ValueError(f"no Python {minor} release before {cutoff}")
    date, version, item = max(found, key=lambda entry: entry[0])
    resource = str(item["resource_uri"]).rstrip("/").rsplit("/", 1)[-1]
    return version, date, resource


def fetch(
    downloads: Path,
    extracted: Path,
    projects: Sequence[CleanProject] = CLEAN_PROJECTS,
) -> Sources:
    """Pin, download, verify and extract every project and the stdlib."""
    roots: dict[str, Path] = {}
    releases: dict[str, Release] = {}
    for project in projects:
        release = select_release(_get_json(_PYPI.format(name=project.name)))
        archive = _download(release, downloads)
        roots[project.name] = _extract(archive, extracted)
        releases[project.name] = release
    version, date, resource = select_python(_get_json(_PYTHON_RELEASES))
    tarball = f"Python-{version}.tgz"
    item = next(
        item
        for item in _get_json(_PYTHON_FILES.format(id=resource))
        if str(item["url"]).endswith(f"/{tarball}")
    )
    python = Release(
        version=version,
        uploaded=date,
        requires_python=STDLIB_MINOR,
        url=item["url"],
        digest=item.get("sha256_sum") or item["md5_sum"],
        digest_kind="sha256" if item.get("sha256_sum") else "md5",
    )
    root = _extract(
        _download(python, downloads),
        extracted,
        keep=lambda name: "/Lib/" in name,
    )
    return Sources(roots, releases, root / "Lib", python)


def _get_json(url: str) -> Any:  # noqa: ANN401 - parsed JSON
    request = urllib.request.Request(  # noqa: S310 - fixed https URLs
        url, headers={"User-Agent": _USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
        return json.load(response)


def _download(release: Release, downloads: Path) -> Path:
    target = downloads / release.url.rsplit("/", 1)[-1]
    if not (target.is_file() and _digest(target, release) == release.digest):
        downloads.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(  # noqa: S310 - fixed https URLs
            release.url, headers={"User-Agent": _USER_AGENT}
        )
        with urllib.request.urlopen(request, timeout=300) as response:  # noqa: S310
            target.write_bytes(response.read())
    if _digest(target, release) != release.digest:
        target.unlink()
        raise ValueError(f"{release.digest_kind} mismatch for {release.url}")
    return target


def _digest(path: Path, release: Release) -> str:
    return hashlib.new(release.digest_kind, path.read_bytes()).hexdigest()


def _extract(
    archive: Path,
    extracted: Path,
    keep: Callable[[str], bool] = lambda _: True,
) -> Path:
    """Extract into a fresh directory and return the archive's single top directory."""
    name = archive.name.removesuffix(".tar.gz").removesuffix(".tgz")
    target = extracted / name
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    with tarfile.open(archive) as tar:
        members = [member for member in tar.getmembers() if keep(member.name)]
        tar.extractall(target, members=members, filter="data")
    tops = [item for item in target.iterdir() if item.is_dir()]
    if len(tops) != 1:
        raise ValueError(f"{archive.name}: expected one top-level directory")
    return tops[0]


@dataclass(frozen=True, slots=True)
class CleanCorpus:
    """Assembled projects: one directory each, with role and SLOC."""

    directories: Mapping[str, Path]
    roles: Mapping[str, str]
    sloc: Mapping[str, int]
    halves: Mapping[str, tuple[str, ...]]
    module_sloc: Mapping[str, int]
    moves: tuple[str, ...]


def assemble(  # noqa: PLR0913 - sources, destination and the role tables
    sources: Mapping[str, Path],
    lib: Path,
    destination: Path,
    config: Config,
    projects: Sequence[CleanProject] = CLEAN_PROJECTS,
    halves: Sequence[StdlibHalf] = STDLIB_HALVES,
) -> CleanCorpus:
    """Copy each project's packages and each stdlib half into `destination`.

    `destination` is replaced. Every project directory holds the `.py` files
    of its importable packages only; every half holds its modules' files,
    after rebalancing.
    """
    shutil.rmtree(destination, ignore_errors=True)
    directories: dict[str, Path] = {}
    roles: dict[str, str] = {}
    for project in projects:
        target = destination / project.name
        for package in project.packages:
            _copy_tree(_package_dir(sources[project.name], package), target)
        directories[project.name], roles[project.name] = target, project.role
    module_sloc = {}
    for half in halves:
        for module in half.modules:
            scratch = destination / "_modules" / module
            _copy_module(lib, module, scratch)
            module_sloc[module] = sloc_of(scratch, config)
    shutil.rmtree(destination / "_modules")
    balanced, moves = rebalance(
        {half.name: half.modules for half in halves}, module_sloc
    )
    for half in halves:
        target = destination / half.name
        for module in balanced[half.name]:
            _copy_module(lib, module, target)
        directories[half.name], roles[half.name] = target, half.role
    return CleanCorpus(
        directories=directories,
        roles=roles,
        sloc={
            name: sloc_of(path, config) for name, path in directories.items()
        },
        halves=balanced,
        module_sloc=module_sloc,
        moves=moves,
    )


def sloc_of(directory: Path, config: Config) -> int:
    """Total SLOC of `directory` as scb-check counts it."""
    result = analyze(directory, config, include_all=True, disable_sg=True)
    return sum(loc for _, loc in result.flags.lines.total_loc_by_file)


def rebalance(
    halves: Mapping[str, Sequence[str]],
    sloc: Mapping[str, int],
    factor: float = 2.0,
) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Move modules until neither half exceeds `factor` times the other.

    Each move takes the module from the larger half that leaves the sizes
    closest (ties by name); it stops when no move narrows the gap.
    """
    if len(halves) != 2:  # noqa: PLR2004 - two halves by definition
        raise ValueError("rebalancing needs exactly two halves")
    current = {name: list(modules) for name, modules in halves.items()}
    moves: list[str] = []
    while True:
        size = {
            name: sum(sloc[m] for m in mods) for name, mods in current.items()
        }
        big, small = sorted(current, key=lambda name: (-size[name], name))
        gap = size[big] - size[small]
        if size[big] <= factor * size[small]:
            break
        options = [m for m in current[big] if 0 < sloc[m] < gap]
        if not options:
            break
        module = min(options, key=lambda m: (abs(gap - 2 * sloc[m]), m))
        current[big].remove(module)
        current[small].append(module)
        moves.append(f"{module}: {big} -> {small}")
    return (
        {name: tuple(modules) for name, modules in current.items()},
        tuple(moves),
    )


def _package_dir(root: Path, package: str) -> Path:
    for base in (root, root / "src"):
        if (base / package / "__init__.py").is_file():
            return base / package
    raise ValueError(f"package {package!r} not found in {root}")


def _copy_tree(package: Path, target: Path) -> None:
    for source in sorted(package.rglob("*.py")):
        relative = source.relative_to(package.parent)
        if _EXCLUDED_DIRS.intersection(relative.parts[1:-1]):
            continue
        if source.name in _EXCLUDED_FILES or not source.is_file():
            continue
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)


def _copy_module(lib: Path, module: str, target: Path) -> None:
    parts = module.split(".")
    package = lib.joinpath(*parts)
    single = lib.joinpath(*parts[:-1], f"{parts[-1]}.py")
    if (package / "__init__.py").is_file():
        for source in sorted(package.rglob("*.py")):
            relative = source.relative_to(lib)
            if _EXCLUDED_DIRS.intersection(relative.parts[:-1]):
                continue
            (target / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target / relative)
    elif single.is_file():
        (target / single.relative_to(lib)).parent.mkdir(
            parents=True, exist_ok=True
        )
        shutil.copyfile(single, target / single.relative_to(lib))
    else:
        raise ValueError(f"standard-library module {module!r} not in {lib}")


def clean_record(
    corpus: CleanCorpus, sources: Sources, cutoff: str = CUTOFF
) -> dict[str, Any]:
    """The `[clean]` section of the split file."""
    projects: dict[str, Any] = {}
    specs = {project.name: project for project in CLEAN_PROJECTS}
    for name, role in corpus.roles.items():
        if name in corpus.halves:
            release = sources.python
            extra: dict[str, Any] = {"modules": list(corpus.halves[name])}
        else:
            release = sources.releases[name]
            extra = {"packages": list(specs[name].packages)}
        projects[name] = {
            "role": role,
            "release": release.version,
            "uploaded": release.uploaded,
            "requires_python": release.requires_python,
            "sloc": corpus.sloc[name],
            f"{release.digest_kind}": release.digest,
            **extra,
        }
    return {
        "cutoff": cutoff,
        **{
            role: [name for name, r in corpus.roles.items() if r == role]
            for role in CLEAN_ROLES
        },
        "stdlib": {
            "python": sources.python.version,
            "moves": list(corpus.moves),
            **{name: list(mods) for name, mods in corpus.halves.items()},
            "module_sloc": dict(sorted(corpus.module_sloc.items())),
        },
        "projects": projects,
    }


def corpus_table(clean: Mapping[str, Any]) -> str:
    """The clean corpus as a Markdown table, from the `[clean]` section."""
    rows = [
        "| Project | Release | Uploaded | Requires Python | SLOC | Role |",
        "|---|---|---|---|---:|---|",
    ]
    rows.extend(
        f"| {name} | {item['release']} | {item['uploaded'][:10]} "
        f"| {item['requires_python']} | {item['sloc']} | {item['role']} |"
        for name, item in clean["projects"].items()
    )
    return "\n".join(rows) + "\n"
