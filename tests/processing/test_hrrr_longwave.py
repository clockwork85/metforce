"""downwelling_lwir from HRRR, and when it is the default."""
import os
import runpy
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from numcodecs import Blosc

from metforce import air, defaults
from metforce.config import MetforceConfig
from metforce.output import build_netcdf_dataset
from metforce.processing import hrrr, nldas2

ROOT = Path(__file__).resolve().parents[2]
HOURS = pd.date_range("2022-10-13 00:00", periods=4, freq="h")
SITE = dict(latitude=32.301, longitude=-90.872)
REQUIRED = SITE | dict(elevation=55, start_range="2022-10-13 00:00", end_range="2022-10-13 03:00")
LONGWAVE = {"downwelling_lwir": {"source": "hrrr"}}


def tile_url(hour, point, level="surface", field="DLWRF"):
    base = f"{air.TILES}/sfc/{hour:%Y%m%d}/{hour:%Y%m%d_%H}z_anl.zarr/{level}/{field}/{level}/{field}"
    return f"{base}/{point.row // 150}.{point.col // 150}"


@pytest.fixture
def archive(monkeypatch):
    """HRRR with 300, 320, 340 and 360 W/m2 and a wind of 4 m/s at the site, and other values around it."""
    point, stored, calls = air.grid_point(**SITE), {}, []

    def add(hour, value, *field):
        block = np.full((150, 150), 111, dtype="<f4")
        block[point.row % 150, point.col % 150] = value
        stored[tile_url(hour, point, *field)] = Blosc().encode(block)

    for i, hour in enumerate(HOURS):
        add(hour, 300 + 20 * i)
        for field in ("UGRD", "VGRD"):
            add(hour, -np.sqrt(8), "10m_above_ground", field)

    def fetch(url, span=None, *, session):
        calls.append(url)
        return stored.get(url)

    monkeypatch.setattr(air, "fetch", fetch)
    monkeypatch.setattr(air, "sleep", lambda _: None)
    return add, stored, calls, point


def longwave(folder, rows=HOURS, parameters=LONGWAVE, site=SITE):
    return hrrr.process_hrrr_data(parameters, rows, **site, tmp_data_folder=str(folder / "cache"))


def test_each_row_has_the_value_of_its_own_hour_and_place(archive, tmp_path):
    result = longwave(tmp_path)
    assert list(result.columns) == ["downwelling_lwir"]
    assert result.index.equals(HOURS)
    assert result.downwelling_lwir.tolist() == [300, 320, 340, 360]


def test_rows_between_hours_are_on_a_straight_line(archive, tmp_path):
    rows = pd.date_range("2022-10-13 00:15", "2022-10-13 02:30", freq="45min")
    assert longwave(tmp_path, rows).downwelling_lwir.tolist() == pytest.approx([305, 320, 335, 350])


def test_a_coarser_series_takes_the_values_at_its_own_times(archive, tmp_path):
    rows = pd.date_range(HOURS[0], HOURS[-1], freq="3h")
    assert longwave(tmp_path, rows).downwelling_lwir.tolist() == [300, 360]


def test_an_hour_that_no_row_uses_is_not_needed(archive, tmp_path):
    _, stored, calls, point = archive
    del stored[tile_url(HOURS[1], point)]
    rows = pd.DatetimeIndex([HOURS[0], HOURS[2] + pd.Timedelta(minutes=30)])
    assert longwave(tmp_path, rows).downwelling_lwir.tolist() == [300, 350]
    assert sorted(calls) == [tile_url(HOURS[i], point) for i in (0, 2, 3)]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_a_download_folder_that_cannot_be_written_is_named(archive, tmp_path):
    folder = tmp_path / "cache-hrrr"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        with pytest.raises(air.AirError, match=f"Cannot keep HRRR downloads in {folder}"):
            longwave(tmp_path)
    finally:
        folder.chmod(0o700)


def test_a_long_list_of_missing_hours_is_cut(archive, tmp_path):
    archive[1].clear()
    with pytest.raises(air.AirError) as error:
        longwave(tmp_path, pd.date_range(HOURS[0], periods=30, freq="h"))
    assert "30 of 30 hours: 2022-10-13T00:00:00Z, " in str(error.value)
    assert "2022-10-13T09:00:00Z and 20 more. Name another source" in str(error.value)


def test_downloads_are_kept_and_used_again(archive, tmp_path):
    _, stored, calls, _ = archive
    first = longwave(tmp_path)
    assert len(calls) == len(HOURS)
    stored.clear()
    pd.testing.assert_frame_equal(longwave(tmp_path), first)
    assert len(calls) == len(HOURS)
    assert (tmp_path / "cache-hrrr").is_dir()


@pytest.mark.parametrize("value", [None, -10000, np.nan, 0, 9999])
def test_an_hour_without_a_value_is_named_and_not_filled(archive, tmp_path, value):
    add, stored, calls, point = archive
    if value is None:
        del stored[tile_url(HOURS[1], point)]
    else:
        add(HOURS[1], value)
    with pytest.raises(air.AirError) as error:
        longwave(tmp_path)
    assert "1 of 4 hours: 2022-10-13T01:00:00Z." in str(error.value)
    assert 'such as "nldas2".' in str(error.value)
    assert any(url.endswith("hrrr.t01z.wrfprsf00.grib2.idx") for url in calls)


def test_the_full_file_is_used_when_a_tile_is_missing(archive, tmp_path, monkeypatch):
    _, stored, _, point = archive
    del stored[tile_url(HOURS[2], point)]
    asked = []

    def reader(cache, hour, at):
        return lambda *field: asked.append((hour, at, field)) or 345.0

    monkeypatch.setattr(air, "grib_reader", reader)
    assert longwave(tmp_path).downwelling_lwir.tolist() == [300, 320, 345, 360]
    assert asked == [(HOURS[2], point, ("surface", "DLWRF"))]


@pytest.mark.parametrize("site, rows, reason", [
    (dict(latitude=60.0, longitude=20.0), HOURS, "outside the HRRR grid"),
    (SITE, pd.date_range("2016-08-23 13:00", periods=2, freq="h"), "longwave from 2016-08-23T14:00:00Z on"),
])
def test_a_site_or_date_without_hrrr_stops_before_any_download(archive, tmp_path, site, rows, reason):
    with pytest.raises(air.AirError, match=reason) as error:
        longwave(tmp_path, rows, site=site)
    assert 'such as "nldas2".' in str(error.value)
    assert archive[2] == []


def test_nothing_is_downloaded_for_another_source(archive, tmp_path):
    assert longwave(tmp_path, parameters={"downwelling_lwir": {"source": "nldas2"}}) is None
    assert archive[2] == []


def sources(optional=None, parameters=None):
    values = dict(required=REQUIRED, optional=optional or {})
    if parameters is not None:
        values["parameters"] = parameters
    settings = MetforceConfig(**values).parameters.parameters
    return {name: entry["source"] for name, entry in settings.items()}


def test_hrrr_is_the_default_where_no_station_measured_longwave():
    before = repr((defaults.default_met, defaults.default_met_grib))
    everything = sources()
    assert everything["downwelling_lwir"] == "hrrr"
    assert everything["temperature"] == "nldas2"
    assert sources(parameters={"temperature": {"source": "nldas2"}})["downwelling_lwir"] == "hrrr"
    # A run with a station after one without: no default is remembered from the other.
    assert sources({"metfile": "station.xlsx"})["downwelling_lwir"] == "met"
    assert sources({"metfile": ""}, {"zenith": {"source": "pvlib"}})["downwelling_lwir"] == "hrrr"
    assert sources({"metfile": ""}) == sources({})
    assert sources({"metfile": "station.xlsx"}, {"zenith": {"source": "pvlib"}})["downwelling_lwir"] == "met"
    assert sources()["downwelling_lwir"] == "hrrr"
    assert repr((defaults.default_met, defaults.default_met_grib)) == before


@pytest.mark.parametrize("source", ["hrrr", "nldas2", "brunt", "met"])
def test_a_named_source_is_kept(source):
    named = {"downwelling_lwir": {"source": source}}
    assert sources(parameters=named)["downwelling_lwir"] == source
    assert sources({"metfile": "station.xlsx"}, named)["downwelling_lwir"] == source


def test_hrrr_is_refused_for_other_rows():
    with pytest.raises(ValueError, match="works for downwelling_lwir, wind_speed, wind_direction only, not for temperature"):
        sources(parameters={"temperature": {"source": "hrrr"}})


@pytest.fixture
def command(archive, monkeypatch, tmp_path):
    """The real command, with a station for everything but the longwave."""
    monkeypatch.chdir(tmp_path)
    rows = pd.date_range("2022-10-12 23:00", "2022-10-13 04:00", freq="5min")
    station = pd.DataFrame({name: 0.0 for name in defaults.default_met_keys.values()}, index=rows)
    station = station.assign(BP_mbar=1010.0, AirT_2M=15.0, RH_2M=60.0, Wind_Spd_2M=2.0, Wind_Dir_2M=180.0, PIR_Flux=250.0)
    station = station.drop(columns=["ZenDeg", "AzDeg"])
    units = pd.DataFrame([["u"] * len(station.columns)], columns=station.columns, index=["units"])
    pd.concat([units, station]).to_excel("station.xlsx")

    def run(source, fmt="both"):
        Path("site.toml").write_text(f"""
[required]
latitude = {SITE["latitude"]}
longitude = {SITE["longitude"]}
elevation = 55
start_range = "2022-10-13 00:00"
end_range = "2022-10-13 03:00"
[optional]
outfile = "{source}.met"
metfile = "station.xlsx"
tmp_grib_folder = "cache"
[parameters.direct_shortwave]
source = "met"
[parameters.diffuse_shortwave]
source = "met"
[parameters.downwelling_lwir]
source = "{source}"
[output]
format = "{fmt}"
""")
        monkeypatch.setattr(sys, "argv", ["metforce.py", "site.toml"])
        runpy.run_path(str(ROOT / "metforce.py"), run_name="__main__")
        return [line.split() for line in Path(f"{source}.met").read_text().splitlines()]

    return run


def test_the_command_changes_only_the_longwave_column(command):
    station, model = command("met"), command("hrrr")
    column = next(line for line in station if line[:1] == ["Day"]).index("LWdwn")
    first = next(i for i, line in enumerate(station) if line[:1] == ["286"])
    assert [line[column] for line in station[first:]] == ["250.00"] * 4
    assert [line[column] for line in model[first:]] == ["300.00", "320.00", "340.00", "360.00"]
    for line in (*station[first:], *model[first:]):
        del line[column]
    assert station[first:] == model[first:]
    assert station[:first] == model[:first]


@pytest.fixture
def nldas(monkeypatch):
    """NLDAS-2 without its account: the same value for each row and hour. Gives the calls."""
    calls = []

    def files(dates, folder):
        calls.append(len(dates))
        return {date: "file" for date in dates}

    monkeypatch.setattr(nldas2, "pull_nldas2_files", files)
    monkeypatch.setattr(nldas2, "build_nldas2_df", lambda names, files, *site: pd.DataFrame(
        {name: 10.0 for name in names}, index=pd.DatetimeIndex(sorted(files))))
    return calls


def default_run(folder, site=SITE):
    process = runpy.run_path(str(ROOT / "metforce.py"))["process_met_data"]
    parameters = MetforceConfig(required=REQUIRED, optional={}).parameters.parameters
    return process(**site, start_range="2022-10-13 00:00", end_range="2022-10-13 03:00", parameters=parameters,
                   tmp_data_folder=str(folder / "cache"), freq="1h", elevation=55)


def test_a_run_without_a_station_takes_longwave_and_wind_from_hrrr(archive, nldas, tmp_path):
    result = default_run(tmp_path)
    assert result.index.equals(HOURS)
    assert result.downwelling_lwir.tolist() == [300, 320, 340, 360]
    assert result.wind_speed.tolist() == pytest.approx([4 * 0.52403] * 4, abs=1e-4)
    assert result.wind_direction.tolist() == pytest.approx([45 + air.grid_north(archive[3].longitude)] * 4, abs=0.01)
    assert result.temperature.tolist() == result.pressure.tolist() == [10] * 4
    assert nldas == [4]


def test_a_site_without_hrrr_stops_before_the_longer_downloads(archive, nldas, tmp_path):
    with pytest.raises(air.AirError, match="outside the HRRR grid"):
        default_run(tmp_path, dict(latitude=60.0, longitude=20.0))
    assert nldas == []


def test_the_command_names_a_missing_hour_and_writes_nothing(archive, command):
    del archive[1][tile_url(HOURS[3], archive[3])]
    with pytest.raises(SystemExit, match="2022-10-13T03:00:00Z"):
        command("hrrr")
    assert not Path("hrrr.met").exists() and not Path("hrrr.nc").exists()


def test_the_netcdf_file_says_where_the_longwave_is_from():
    data = pd.DataFrame({"downwelling_lwir": [300.0, 320.0]}, index=HOURS[:2])
    parameters = {"downwelling_lwir": {"source": "hrrr", "metadata": {"comment": "For the clear days."}}}
    ds = build_netcdf_dataset(data, meta=REQUIRED | dict(elevation_m=55), parameters=parameters)
    facts = ds["surface_downwelling_longwave_flux_in_air"].attrs
    assert (facts["source"], facts["spatial_resolution"], facts["cell_methods"]) == ("hrrr", "3 km", "time: point")
    assert "clouds included" in facts["comment"] and facts["comment"].endswith("For the clear days.")
    assert facts["data_type"] == "reanalysis" and "references" not in facts
    two_hours = build_netcdf_dataset(data.set_axis(HOURS[:3:2]), meta=REQUIRED | dict(elevation_m=55), parameters=parameters)
    assert two_hours["surface_downwelling_longwave_flux_in_air"].attrs["cell_methods"] == "time: mean"
    assert "hrrr" in ds.attrs["source"]
    parameters["downwelling_lwir"]["metadata"] = {"comment_replace": "Mine.", "references": "A paper."}
    ds = build_netcdf_dataset(data, meta=REQUIRED | dict(elevation_m=55), parameters=parameters)
    facts = ds["surface_downwelling_longwave_flux_in_air"].attrs
    assert (facts["comment"], facts["references"]) == ("Mine.", "A paper.")
