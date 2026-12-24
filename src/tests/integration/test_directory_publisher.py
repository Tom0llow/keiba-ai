"""Verify that directory publication accepts only a new output below an existing parent."""

from collections.abc import Callable
from pathlib import Path

import pytest

from data.storage.directory_publisher import publish_directory, require_new_output

NOT_NEW = r"^output must be a new non-symbolic-link path$"
NO_PARENT = r"^output parent directory must already exist$"


def _publish(output: Path) -> None:
    with publish_directory(output) as staging:
        (staging / "result.txt").write_text("done", encoding="utf-8")


CHECKS = pytest.mark.parametrize("check", [require_new_output, _publish])


def test_a_new_output_is_accepted_without_creating_anything(tmp_path: Path) -> None:
    require_new_output(tmp_path / "output")
    assert list(tmp_path.iterdir()) == []


def test_publication_exposes_the_completed_directory_only(tmp_path: Path) -> None:
    _publish(tmp_path / "output")
    assert [path.name for path in tmp_path.iterdir()] == ["output"]
    assert (tmp_path / "output/result.txt").read_text(encoding="utf-8") == "done"


@CHECKS
@pytest.mark.parametrize("kind", ["file", "directory"])
def test_an_existing_output_is_rejected_and_kept(
    tmp_path: Path, check: Callable[[Path], None], kind: str
) -> None:
    output = tmp_path / "output"
    if kind == "file":
        output.write_text("keep", encoding="utf-8")
    else:
        output.mkdir()
    with pytest.raises(ValueError, match=NOT_NEW):
        check(output)
    assert list(tmp_path.iterdir()) == [output]
    assert output.is_dir() if kind == "directory" else output.read_text(encoding="utf-8") == "keep"


@CHECKS
def test_a_dangling_symbolic_link_is_rejected(
    tmp_path: Path, check: Callable[[Path], None]
) -> None:
    link = tmp_path / "output"
    try:
        link.symlink_to(tmp_path / "missing-target", target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links cannot be created in this environment")
    with pytest.raises(ValueError, match=NOT_NEW):
        check(link)
    assert link.is_symlink()
    assert not (tmp_path / "missing-target").exists()


@CHECKS
def test_a_missing_parent_is_rejected_and_not_created(
    tmp_path: Path, check: Callable[[Path], None]
) -> None:
    with pytest.raises(ValueError, match=NO_PARENT):
        check(tmp_path / "missing/output")
    assert list(tmp_path.iterdir()) == []
