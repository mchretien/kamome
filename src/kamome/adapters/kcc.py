"""Kindle Comic Converter (KCC) command-line wrapper."""

from __future__ import annotations

import asyncio
import os
import signal
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from kamome.logging_setup import get_logger

log = get_logger(__name__)
DEFAULT_TIMEOUT = 45 * 60.0  # upper bound, whatever the size
BASE_TIMEOUT = 5 * 60.0
PER_PAGE_TIMEOUT = 5.0
DEFAULT_WORKERS = 3
OUTPUT_TAIL = 2000


class KccError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class KccJob:
    source: Path  # absolute path to a CBZ (KCC needs absolute paths)
    output_dir: Path
    filename: str  # without extension
    title: str
    profile: str
    author: str = ""
    language: str = "fr"
    pages: int = 0  # known page count, to size the timeout


def build_command(binary: str, job: KccJob) -> list[str]:
    command = [
        binary,
        "--profile",
        job.profile,
        "--manga-style",  # right-to-left reading, split spreads in reading order
        "--upscale",  # small scans are enlarged to the screen size
        "--format",
        "EPUB",
        "--nokepub",
        "--title",
        job.title,
        "--filename",
        job.filename,
        "--language",
        job.language,
        "--output",
        str(job.output_dir),
    ]
    if job.author:
        command += ["--author", job.author]
    command.append(str(job.source.resolve()))
    return command


def worker_env(workers: int) -> dict[str, str]:
    """KCC starts one image process per CPU it sees (32 on a big host), which
    exhausts the container's memory and can leave KCC hung forever when one of
    them is killed. Python 3.13 reads PYTHON_CPU_COUNT for that count."""
    return {**os.environ, "PYTHON_CPU_COUNT": str(max(1, workers))}


class KccConverter:
    def __init__(
        self, binary: str, timeout: float = DEFAULT_TIMEOUT, workers: int = DEFAULT_WORKERS
    ) -> None:
        self.binary = binary
        self.timeout = timeout
        self.workers = workers

    def timeout_for(self, job: KccJob) -> float:
        if job.pages <= 0:
            return self.timeout
        return min(self.timeout, BASE_TIMEOUT + PER_PAGE_TIMEOUT * job.pages)

    async def convert(self, job: KccJob) -> Path:
        job.output_dir.mkdir(parents=True, exist_ok=True)
        command = build_command(self.binary, job)
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=str(job.output_dir),
                env=worker_env(self.workers),
                start_new_session=True,  # so a timeout can stop KCC's workers too
            )
        except OSError as exc:
            raise KccError("kcc.not_found", type(exc).__name__) from exc
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=self.timeout_for(job))
        except (TimeoutError, asyncio.CancelledError) as exc:
            _kill_group(process.pid)
            await process.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise KccError("kcc.timeout") from exc
        output = stdout.decode("utf-8", "replace")[-OUTPUT_TAIL:]
        if process.returncode != 0:
            log.warning("kcc.failed", returncode=process.returncode, output=output)
            raise KccError("kcc.failed", output.strip().splitlines()[-1] if output.strip() else "")
        produced = sorted(job.output_dir.glob("*.epub"), key=lambda p: p.stat().st_mtime)
        if not produced:
            raise KccError("kcc.no_output", output.strip()[-200:])
        return produced[-1]


def _kill_group(pid: int) -> None:
    """Stop KCC and its worker processes (they share its session)."""
    with suppress(ProcessLookupError, PermissionError, AttributeError):
        os.killpg(pid, signal.SIGKILL)
