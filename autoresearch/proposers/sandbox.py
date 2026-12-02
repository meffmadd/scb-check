"""The sandbox boundary: create, upload, run, download and delete, through OpenShell.

`Backend` is the seam the increment uses; `OpenShell` drives the `openshell`
command line against the local gateway. Tests replace it with a fake backed
by temporary directories.

Secrets never travel in arguments: `run` takes them on standard input, so
they do not appear in the process list, the sandbox's stored configuration
or any file. Commands run in the sandbox's working directory without a login
shell, so the image's environment is what they see.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Callable
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Protocol

from autoresearch.proposers.layout import LIMITS
from autoresearch.proposers.layout import WORKDIR

type LineSink = Callable[[str], None]

_GRACE_SECONDS = 120
_READY_SECONDS = 600


def _bounded(stream: IO[bytes], limit: int) -> bytes:
    """Read a stream to its end, keeping at most `limit` bytes."""
    kept = stream.read(limit)
    while stream.read(1 << 16):
        pass
    return kept


TOKEN_ENV = "CLAUDE_CODE_OAUTH_TOKEN"  # noqa: S105 - the variable's name


def host_environment() -> dict[str, str]:
    """The environment for host child processes: this one's, without the token."""
    return {key: value for key, value in os.environ.items() if key != TOKEN_ENV}


class SandboxError(RuntimeError):
    """Raised when OpenShell fails to create, sync or reach a sandbox."""


class Backend(Protocol):
    """What the increment needs from a sandbox provider."""

    def exists(self, name: str) -> bool:
        """Whether the sandbox exists and is usable."""
        ...

    def create(self, name: str) -> None:
        """Create the sandbox from the proposer image under the network policy."""
        ...

    def upload(self, name: str, local: Path) -> None:
        """Upload the folder `local` into the working directory, as `local.name`."""
        ...

    def run(
        self,
        name: str,
        argv: Sequence[str],
        *,
        stdin: bytes = b"",
        timeout: float | None = None,
        on_line: LineSink | None = None,
    ) -> int:
        """Run `argv` in the working directory; return its exit status.

        Standard output goes to `on_line` line by line as it arrives, then
        standard error.
        """
        ...

    def download(self, name: str, path: str, local: Path) -> bool:
        """Download `path` (relative to the working directory) to `local`.

        Returns `False` when `path` does not exist.
        """
        ...

    def delete(self, name: str) -> None:
        """Delete the sandbox; an absent one is fine."""
        ...

    def image_id(self) -> str:
        """The ID of the image sandboxes are created from."""
        ...


@dataclass(frozen=True, slots=True)
class OpenShell:
    """The local OpenShell gateway, through the `openshell` command."""

    image: str
    policy: Path
    executable: str = "openshell"

    def _call(
        self, *args: str, check: bool = True, timeout: float = 600
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(  # noqa: S603 - fixed executable, no shell
            [self.executable, *args],
            env=host_environment(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if check and result.returncode != 0:
            raise SandboxError(
                f"openshell {' '.join(args[:3])} failed "
                f"({result.returncode}): {result.stderr.strip()[-2000:]}"
            )
        return result

    def exists(self, name: str) -> bool:  # noqa: D102 - see Backend
        result = self._call(
            "sandbox", "get", name, "--output", "json", check=False
        )
        if result.returncode != 0:
            return False
        try:
            phase = json.loads(result.stdout).get("phase", "")
        except (json.JSONDecodeError, AttributeError):
            phase = ""
        return str(phase).lower() == "ready"

    def create(self, name: str) -> None:  # noqa: D102 - see Backend
        self.delete(name)
        self._call(
            "sandbox",
            "create",
            "--name",
            name,
            "--from",
            self.image,
            "--policy",
            str(self.policy),
            "--detach",
            "--no-tty",
            "--no-auto-providers",
            timeout=1800,
        )
        # `--detach` returned with the sandbox ready in every observed case;
        # wait anyway rather than rely on it.
        deadline = time.monotonic() + _READY_SECONDS
        while not self.exists(name):
            if time.monotonic() > deadline:
                raise SandboxError(f"sandbox {name} did not become ready")
            time.sleep(2)

    def upload(self, name: str, local: Path) -> None:  # noqa: D102 - see Backend
        # The sources live outside version control, but the command filters
        # by .gitignore inside a work tree; the staged folder must arrive whole.
        self._call(
            "sandbox",
            "upload",
            name,
            str(local),
            WORKDIR,
            "--no-git-ignore",
            timeout=1800,
        )

    def run(  # noqa: D102 - see Backend
        self,
        name: str,
        argv: Sequence[str],
        *,
        stdin: bytes = b"",
        timeout: float | None = None,
        on_line: LineSink | None = None,
    ) -> int:
        command = [
            self.executable,
            "sandbox",
            "exec",
            name,
            "--no-tty",
            "--no-login-shell",
            "--workdir",
            WORKDIR,
            "--timeout",
            str(round(timeout) if timeout else 0),
            "--",
            *argv,
        ]
        process = subprocess.Popen(  # noqa: S603 - fixed executable, no shell
            command,
            env=host_environment(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert process.stdin is not None  # noqa: S101 - set by PIPE
        assert process.stdout is not None  # noqa: S101 - set by PIPE
        stderr = process.stderr
        assert stderr is not None  # noqa: S101 - set by PIPE
        process.stdin.write(stdin)
        process.stdin.close()
        errors: list[bytes] = []
        reader = threading.Thread(
            target=lambda: errors.append(_bounded(stderr, LIMITS.error_bytes)),
            daemon=True,
        )
        reader.start()
        timer = (
            threading.Timer(timeout + _GRACE_SECONDS, process.kill)
            if timeout
            else None
        )
        if timer:
            timer.start()
        try:
            # A line longer than the limit arrives in pieces, so that no
            # single read holds more than that in memory.
            while raw := process.stdout.readline(LIMITS.output_line_bytes):
                if on_line is not None:
                    on_line(raw.decode("utf-8", errors="replace"))
            status = process.wait()
        finally:
            if timer:
                timer.cancel()
            reader.join(timeout=5)
        # Standard error follows standard output, so that errors printed
        # there (a subscription limit, a failed exec) reach the transcript.
        if on_line is not None:
            text = b"".join(errors).decode("utf-8", errors="replace")
            for line in text.splitlines():
                on_line(f"{line}\n")
        return status

    def download(self, name: str, path: str, local: Path) -> bool:  # noqa: D102 - see Backend
        probe = self.run(name, ["test", "-e", path])
        if probe != 0:
            return False
        local.parent.mkdir(parents=True, exist_ok=True)
        self._call(
            "sandbox",
            "download",
            name,
            f"{WORKDIR}/{path}",
            str(local),
            timeout=1800,
        )
        return True

    def delete(self, name: str) -> None:  # noqa: D102 - see Backend
        if self._call("sandbox", "get", name, check=False).returncode != 0:
            return
        self._call("sandbox", "delete", name)
        # Deletion is accepted before cleanup ends; wait until the name is free.
        deadline = time.monotonic() + _GRACE_SECONDS
        while self._call("sandbox", "get", name, check=False).returncode == 0:
            if time.monotonic() > deadline:
                raise SandboxError(f"sandbox {name} was not deleted in time")
            time.sleep(2)

    def logs(self, name: str) -> str:
        """The sandbox's recent supervisor log, for checks."""
        return self._call("logs", name, "--since", "30m", check=False).stdout

    def image_id(self) -> str:  # noqa: D102 - see Backend
        result = subprocess.run(  # noqa: S603 - fixed executable, no shell
            ["docker", "image", "inspect", "--format", "{{.Id}}", self.image],  # noqa: S607 - docker from PATH
            env=host_environment(),
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise SandboxError(
                f"image {self.image} not found; build it with the image command"
            )
        return result.stdout.strip()
