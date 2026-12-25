"""cleanup_folder removes a run's own downloads, after they were read, and nothing else."""
from pathlib import Path

import pandas as pd
import pytest
import xarray as xr

from metforce.processing import nldas2

HOURS = pd.date_range("2022-10-13 00:00", periods=3, freq="1h")


def file_name(hour):
    return f"NLDAS_FORA0125_H.A{hour:%Y%m%d.%H%M}.020.nc"


def write_hour(path, hour, kelvin):
    xr.Dataset(
        {"Tair": (("time", "lat", "lon"), [[[kelvin]]])},
        coords={"time": [hour], "lat": [32.3], "lon": [-90.9]},
    ).to_netcdf(path)


@pytest.fixture
def run(monkeypatch, tmp_path):
    folder = tmp_path / "downloads"
    folder.mkdir()
    (folder / "my-notes.txt").write_text("keep me")

    def download(granules, directory):
        # Like the real tool, a file that is already there is returned and not fetched again.
        paths = []
        for i, hour in enumerate(HOURS):
            path = Path(directory) / file_name(hour)
            if not path.exists():
                write_hour(path, hour, 283.15 + i)
            paths.append(path)
        return paths

    monkeypatch.setattr(nldas2, "_earthaccess_login", lambda: None)
    monkeypatch.setattr(nldas2.ea, "search_data", lambda **kwargs: list(HOURS))
    monkeypatch.setattr(nldas2.ea, "download", download)

    def process(cleanup, directory=folder, parameter="temperature"):
        return nldas2.process_nldas2_data(
            parameters={parameter: {"source": "nldas2"}},
            metdata=None,
            date_range=HOURS,
            latitude=32.3,
            longitude=-90.9,
            tmp_data_folder=str(directory),
            pull_nldas2=True,
            cleanup_folder=cleanup,
            interp_method="time",
        )

    return process, folder


def left(folder):
    return sorted(path.name for path in folder.iterdir())


def test_cleanup_reads_first_and_keeps_other_files(run):
    process, folder = run
    write_hour(folder / file_name(HOURS[0]), HOURS[0], 280.15)  # From another run.

    df = process(cleanup=True)

    assert df["temperature"].tolist() == pytest.approx([10, 11, 12])
    assert left(folder) == [file_name(HOURS[0]), "my-notes.txt"]


def test_cleanup_creates_a_missing_folder(run):
    process, folder = run
    process(cleanup=True, directory=folder / "new")
    assert left(folder / "new") == []


def test_cleanup_after_a_failed_reading(run, monkeypatch):
    process, folder = run
    opened, still_open = [], []
    open_dataset = nldas2.xr.open_dataset

    def track(*args, **kwargs):
        ds = open_dataset(*args, **kwargs)
        opened.append(ds)
        ds.set_close(lambda close=ds._close: (still_open.remove(ds), close()))
        still_open.append(ds)
        return ds

    cleanup = nldas2.tempfile.TemporaryDirectory.cleanup
    at_cleanup = []
    monkeypatch.setattr(nldas2.xr, "open_dataset", track)
    monkeypatch.setattr(
        nldas2.tempfile.TemporaryDirectory, "cleanup",
        lambda self: (at_cleanup.append(len(still_open)), cleanup(self)),
    )

    # The files hold only the temperature.
    with pytest.raises((KeyError, AttributeError), match="PSurf"):
        process(cleanup=True, parameter="pressure")

    assert len(opened) == 1
    assert at_cleanup == [0]
    assert left(folder) == ["my-notes.txt"]


def test_without_cleanup_downloads_stay_and_are_used_again(run):
    process, folder = run
    write_hour(folder / file_name(HOURS[0]), HOURS[0], 280.15)

    df = process(cleanup=False)

    assert df["temperature"].tolist() == pytest.approx([7, 11, 12])
    assert left(folder) == [*map(file_name, HOURS), "my-notes.txt"]
