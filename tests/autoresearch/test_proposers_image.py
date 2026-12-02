"""What the proposer image holds: the build context, and the built image itself."""

# ruff: noqa: S603, S607 - fixed commands: the test interpreter and docker

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from autoresearch.proposers import layout as sandbox
from autoresearch.proposers.image import build_context
from autoresearch.proposers.settings import load_proposer_settings
from autoresearch.scorer.roles import DataLayout
from autoresearch.scorer.splits import DEFAULT_SPLIT_FILE

REPO = Path(__file__).resolve().parents[2]


def _hidden_names() -> list[str]:
    """Names of the held-out clean projects and benchmark problems."""
    split = tomllib.loads(DEFAULT_SPLIT_FILE.read_text("utf-8"))
    clean = [*split["clean"]["gate"], *split["clean"]["final"]]
    problems = [*split["benchmark"]["validation"], *split["benchmark"]["test"]]
    return [*clean, *problems, "SlopCodeBench", "slop-code-bench"]


@pytest.fixture(scope="module")
def context(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The build context, from a train store whose configuration has comments."""
    root = tmp_path_factory.mktemp("image")
    config = root / "run.scb-check.toml"
    config.write_text(
        "# Report config for some-benchmark-run.toml\n"
        'exclude = ["**/vendor/**", "**/.deps/**"]\n',
        encoding="utf-8",
    )
    data = DataLayout(root / "data")
    data.store("train").mkdir(parents=True)
    (data.store("train") / "store.json").write_text(
        json.dumps({"config": str(config)}), encoding="utf-8"
    )
    return build_context(root / "context", load_proposer_settings(), data, REPO)


def test_the_image_code_is_preflight_and_the_modules_it_imports(
    context: Path,
) -> None:
    """The image code is preflight and the modules it imports."""
    probe = (
        "import json, sys; sys.path.insert(0, sys.argv[1]); "
        "import autoresearch.proposers.preflight as p; "
        "print(p.__file__); "
        "print(json.dumps(sorted(m for m in sys.modules "
        "if m.split('.')[0] == 'autoresearch')))"
    )

    result = subprocess.run(
        [sys.executable, "-I", "-c", probe, str(context)],
        capture_output=True,
        text=True,
        check=True,
    )

    where, modules = result.stdout.splitlines()
    assert where.startswith(str(context))
    shipped = {
        ".".join(
            (
                "autoresearch",
                *path.relative_to(context / "autoresearch")
                .with_suffix("")
                .parts,
            )
        ).removesuffix(".__init__")
        for path in (context / "autoresearch").rglob("*.py")
    }
    assert shipped == set(json.loads(modules))


def test_the_image_code_names_no_hidden_project_or_problem(
    context: Path,
) -> None:
    """The image code names no hidden project or problem."""
    texts = {
        path.name: path.read_text("utf-8").lower()
        for path in context.rglob("*")
        if path.is_file() and path.suffix in {".py", ".toml"}
    }
    assert not (context / "autoresearch" / "scorer" / "corpus.py").exists()
    assert not (context / "autoresearch" / "scorer" / "splits.py").exists()
    for name in _hidden_names():
        found = [file for file, text in texts.items() if name.lower() in text]
        assert not found, (name, found)
    assert tomllib.loads((context / "scb-check.toml").read_text("utf-8")) == {
        "exclude": ["**/vendor/**", "**/.deps/**"]
    }


_IMAGE = load_proposer_settings().image_tag


def _image_available() -> bool:
    if shutil.which("docker") is None:
        return False
    return (
        subprocess.run(
            ["docker", "image", "inspect", _IMAGE],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def _in_image(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "sh", _IMAGE, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.integration
@pytest.mark.skipif(not _image_available(), reason="proposer image not built")
def test_the_built_image_provides_the_brief_commands_and_no_python_source() -> (
    None
):
    """The built image provides the brief's commands and no Python source."""
    commands = " ".join(sandbox.COMMANDS)
    tools = _in_image(
        f"for c in {commands} claude; do command -v $c || exit 1; done; "
        "preflight --help >/dev/null && ast-grep --version"
    )
    sources = _in_image(
        "find / -xdev -name '*.py' -not -path '/proc/*' 2>/dev/null | head -5"
    )
    packages = _in_image("ls /opt/venv/lib/python3.12/site-packages")
    metadata = _in_image(
        "cat /opt/venv/lib/python3.12/site-packages/scb_check-*.dist-info/METADATA"
    )

    assert tools.returncode == 0, tools.stderr
    assert sources.stdout == ""
    assert "rich" not in packages.stdout.split()
    assert "scb_check" in packages.stdout.split()
    assert metadata.stdout.startswith("Metadata-Version")
    for name in _hidden_names():
        assert name.lower() not in metadata.stdout.lower()
