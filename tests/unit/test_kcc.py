"""KCC command line and process handling (with a stand-in executable)."""

from __future__ import annotations

import itertools
import stat
import sys
from pathlib import Path

import pytest

from kamome.adapters.kcc import KccConverter, KccError, KccJob, build_command

SCRIPT = """#!{python}
import sys, pathlib
args = sys.argv[1:]
mode = {mode!r}
if mode == "fail":
    print("Traceback...\\nError: broken input")
    sys.exit(2)
out = pathlib.Path(args[args.index("--output") + 1])
name = args[args.index("--filename") + 1]
if mode == "ok":
    (out / (name + ".epub")).write_bytes(b"PK epub")
print("done")
"""


def job(tmp_path: Path) -> KccJob:
    source = tmp_path / "book.cbz"
    source.write_bytes(b"PK")
    return KccJob(
        source=source,
        output_dir=tmp_path / "out",
        filename="Saga - Tome 01",
        title="Saga - Tome 01",
        profile="KPW5",
        author="A. Author",
    )


def fake_kcc(tmp_path: Path, mode: str) -> str:
    path = tmp_path / f"kcc-{mode}"
    path.write_text(SCRIPT.format(python=sys.executable, mode=mode), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_build_command(tmp_path: Path) -> None:
    command = build_command("kcc-c2e", job(tmp_path))
    assert command[0] == "kcc-c2e"
    for flag in ("--manga-style", "--upscale", "--nokepub"):
        assert flag in command
    pairs = dict(itertools.pairwise(command))
    assert pairs["--profile"] == "KPW5"
    assert pairs["--format"] == "EPUB"
    assert pairs["--title"] == "Saga - Tome 01"
    assert pairs["--author"] == "A. Author"
    assert pairs["--language"] == "fr"
    assert Path(command[-1]).is_absolute()


def test_no_author_flag_when_unknown(tmp_path: Path) -> None:
    base = job(tmp_path)
    command = build_command(
        "kcc", KccJob(base.source, base.output_dir, base.filename, base.title, base.profile)
    )
    assert "--author" not in command


@pytest.mark.skipif(sys.platform == "win32", reason="needs an executable script")
async def test_convert_returns_the_epub(tmp_path: Path) -> None:
    epub = await KccConverter(fake_kcc(tmp_path, "ok")).convert(job(tmp_path))
    assert epub.name == "Saga - Tome 01.epub"
    assert epub.read_bytes() == b"PK epub"


@pytest.mark.skipif(sys.platform == "win32", reason="needs an executable script")
@pytest.mark.parametrize(("mode", "code"), [("fail", "kcc.failed"), ("silent", "kcc.no_output")])
async def test_convert_errors(tmp_path: Path, mode: str, code: str) -> None:
    with pytest.raises(KccError) as err:
        await KccConverter(fake_kcc(tmp_path, mode)).convert(job(tmp_path))
    assert err.value.code == code
    if mode == "fail":
        assert err.value.detail == "Error: broken input"


async def test_missing_binary(tmp_path: Path) -> None:
    with pytest.raises(KccError) as err:
        await KccConverter(str(tmp_path / "nope")).convert(job(tmp_path))
    assert err.value.code == "kcc.not_found"


@pytest.mark.skipif(sys.platform == "win32", reason="needs an executable script")
async def test_timeout(tmp_path: Path) -> None:
    path = tmp_path / "slow"
    path.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    with pytest.raises(KccError) as err:
        await KccConverter(str(path), timeout=0.5).convert(job(tmp_path))
    assert err.value.code == "kcc.timeout"


def test_worker_count_and_timeout(tmp_path: Path) -> None:
    from kamome.adapters.kcc import worker_env

    assert worker_env(3)["PYTHON_CPU_COUNT"] == "3"
    assert worker_env(0)["PYTHON_CPU_COUNT"] == "1"
    converter = KccConverter("kcc", timeout=3600)
    base = job(tmp_path)
    assert converter.timeout_for(base) == 3600
    sized = KccJob(base.source, base.output_dir, base.filename, base.title, base.profile, pages=100)
    assert converter.timeout_for(sized) == 300 + 5 * 100
    huge = KccJob(base.source, base.output_dir, base.filename, base.title, base.profile, pages=9999)
    assert converter.timeout_for(huge) == 3600


@pytest.mark.skipif(sys.platform == "win32", reason="needs an executable script")
async def test_kcc_sees_the_worker_limit(tmp_path: Path) -> None:
    path = tmp_path / "count"
    path.write_text(
        f"#!{sys.executable}\nimport os, sys, pathlib\nargs = sys.argv[1:]\n"
        "out = pathlib.Path(args[args.index('--output') + 1])\n"
        "(out / f'{os.process_cpu_count()}.epub').write_bytes(b'PK')\n",
        encoding="utf-8",
    )
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    epub = await KccConverter(str(path), workers=2).convert(job(tmp_path))
    assert epub.name == "2.epub"
