"""Publish one completed directory and remove private staging on every failure."""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def require_new_output(output: Path) -> None:
    """Reject an output that exists or is a symbolic link, or whose parent is missing."""
    if output.exists() or output.is_symlink():
        raise ValueError("output must be a new non-symbolic-link path")
    if not output.parent.is_dir():
        raise ValueError("output parent directory must already exist")


@contextmanager
def publish_directory(output: Path) -> Iterator[Path]:
    """Yield same-parent staging, then expose it with one directory rename."""
    require_new_output(output)
    parent = output.parent
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.staging-", dir=parent))
    try:
        if staging.resolve().parent != parent.resolve():
            raise ValueError("staging directory escaped the output parent")
        yield staging
        if output.exists() or output.is_symlink():
            raise ValueError("output appeared before publication")
        staging.rename(output)
    except BaseException as exc:
        if staging.exists():
            if staging.resolve().parent != parent.resolve():
                raise RuntimeError("refusing to remove staging outside the output parent") from exc
            shutil.rmtree(staging)
        raise
