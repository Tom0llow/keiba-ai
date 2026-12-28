"""Execute processed-data publication and report command results."""

from __future__ import annotations

from pathlib import Path

import typer

from cli.options import DataConfigOption
from configuration.data_paths import DataPaths
from data.storage.snapshot_builder import SnapshotBuilder
from jra_van_retriever.acquisition.acquisition_lock import AcquisitionBlocked, publication_lock


def preprocess_rebuild(
    data_config: DataConfigOption = Path("configs/data.toml"),
) -> None:
    """Rebuild a complete Parquet snapshot without retrieving new raw data."""
    try:
        with publication_lock(DataPaths.from_toml(data_config)):
            tables = SnapshotBuilder.from_toml(data_config).rebuild()
    except AcquisitionBlocked as exc:
        typer.echo(f"preprocess rebuild refused: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"processed snapshot published: {len(tables)} tables")
