import csv
import math
import os
import runpy
import sys
from datetime import datetime, timezone
from pathlib import Path
from stat import S_IMODE
from threading import Barrier, Lock, get_ident

import numpy as np
import pandas as pd
import pytest
import requests
import xarray as xr
from numcodecs import Blosc

from metforce import air, output
from metforce.defaults import output_columns


ROOT = Path(__file__).resolve().parents[1]
HOUR = pd.Timestamp("2022-10-13 00:00")
POINT = air.GridPoint(149, 150, 0, 0, 0)


def tile(value, dtype="<f2", *, row=149, col=0):
    block = np.full((150, 150), -10000, dtype=dtype)
    block[row, col] = value
    return Blosc().encode(block)


@pytest.fixture
def archive(monkeypatch):
    # Isothermal 280 K. For constant specific humidity q, W = q * delta P / g.
    # The hydrostatic scale height is R*T*(1 + 0.608*q)/g.
    monkeypatch.setattr(air, "LEVELS", (1000, 800, 600, 400, 200, 50))
    chunks = {}
    calls = []

    def add(hour, high=False, cloud=8, ground=50):
        ground = 2000 if high else ground
        pressure = 820 if high else 1010
        scale = 287.05 * 280 * (1 + 0.608 * 0.001) / 9.80665
        values = {
            ("surface", "HGT"): tile(ground),
            ("surface", "PRES"): tile(pressure * 100, "<f4"),
            ("2m_above_ground", "TMP"): tile(280),
            ("2m_above_ground", "SPFH"): tile(.001, "<f4"),
            air.WATER: tile(.001 * (pressure - 50) * 100 / 9.80665, "<f4"),
            air.LONGWAVE: tile(333),
        }
        if cloud is not None:
            values[air.CLOUD] = tile(cloud)
        for p in air.LEVELS:
            level = f"{p}mb"
            values[level, "HGT"] = tile(ground + scale * math.log(pressure / p), "<f4")
            if p < pressure:
                values[level, "TMP"] = tile(280)
                values[level, "SPFH"] = tile(.001, "<f4")
        # Missing cloud-water tiles are normal for clear air.
        assert not any(field == "CLMR" for _, field in values)
        base = f"{air.TILES}/prs/{hour:%Y%m%d}/{hour:%Y%m%d_%H}z_anl.zarr"
        chunks.update({f"{base}/{l}/{v}/{l}/{v}/0.1": raw for (l, v), raw in values.items()})

    def fetch(url, span=None, *, session):
        calls.append((url, span))
        return chunks.get(url)

    monkeypatch.setattr(air, "fetch", fetch)
    return add, chunks, calls


@pytest.fixture
def cli(monkeypatch, tmp_path):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2022, 10, 13, tzinfo=timezone.utc)

    monkeypatch.setattr(output, "datetime", Clock)
    monkeypatch.chdir(tmp_path)
    ns = runpy.run_path(str(ROOT / "metforce.py"))
    main = ns["_cli"]

    def weather(*args, freq, **kwargs):
        Path("weather-read").write_text(kwargs["tmp_data_folder"])
        return pd.DataFrame(dict.fromkeys(output_columns, 1.0) | {"temperature": 7.1234}, index=pd.date_range(args[2], args[3], freq=freq))

    monkeypatch.setitem(main.__globals__, "process_met_data", weather)

    def run(name, *, options="", fmt="both", start="00:30", end="01:15",
            cleanup=False, latitude=34.25, temporary="cache"):
        config = tmp_path / "site.toml"
        config.write_text(f"""
[required]
latitude = {latitude}
longitude = -89.87
elevation = 62
start_range = "2022-10-13 {start}"
end_range = "2022-10-13 {end}"
[optional]
outfile = "{name}.met"
freq = "15min"
tmp_grib_folder = "{temporary}"
cleanup_folder = {str(cleanup).lower()}
[output]
format = "{fmt}"
{options}
""")
        monkeypatch.setattr(sys, "argv", ["metforce.py", str(config)])
        main()

    return run


def test_tables_match_legacy_outputs_and_round_trip(archive, cli, monkeypatch, tmp_path, capsys):
    add, _, calls = archive
    for i in range(3):
        add(HOUR + pd.Timedelta(hours=i), high=i == 1, cloud=8 if i == 0 else None,
            ground=-0.01 if i == 2 else 50)
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    cli("reference")
    assert calls == []
    assert not Path("reference-air").exists()
    cli("site", options='[air]\nsource = "hrrr"')
    assert Path("site.met").read_bytes() == Path("reference.met").read_bytes()
    with xr.open_dataset("site.nc") as actual, xr.open_dataset("reference.nc") as reference:
        xr.testing.assert_identical(actual, reference)

    with xr.open_dataset("site.nc", group="air") as ds:
        assert list(ds.time.values) == list(pd.date_range(HOUR, periods=3, freq="h").values)
        assert ds.air_pressure.values[1, 0] == 82000
        assert ds.air_pressure.values[0, 1] == 100000
        assert np.isnan(ds.air_pressure.values[1, -1])
        assert ds.height.values[0, 0] == 50
        assert ds.height.values[2, 0] == 0
        assert not np.signbit(ds.height.values[2, 0])
        assert ds.air_temperature.values[0, 0] == pytest.approx(6.85)
        assert ds.relative_humidity.values[0, 0] == pytest.approx(.1637)
        assert ds.attrs["grid_column"] == 150
    with Path("site-air/hours.csv").open() as f:
        hours = list(csv.DictReader(f))
    assert [row["met_temperature_c"] for row in hours] == ["", "7.12", ""]
    assert [row["hrrr_cloud_percent"] for row in hours] == ["8", "", ""]
    assert "1 hours above 5% cloud" in capsys.readouterr().out
    assert all(url.endswith("/0.1") for url, _ in calls)

    monkeypatch.setattr(sys, "argv", ["convert_nc_to_met.py", "site.nc", "--air", "exported"])
    runpy.run_path(str(ROOT / "scripts" / "convert_nc_to_met.py"), run_name="__main__")
    for source in Path("site-air").glob("*.csv"):
        assert source.read_bytes() == (tmp_path / "exported" / source.name).read_bytes()


@pytest.mark.parametrize("fmt", ["netcdf", "met"])
def test_tables_written_for_single_output_formats(archive, cli, monkeypatch, fmt):
    add, _, _ = archive
    add(HOUR)
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    add(HOUR + pd.Timedelta(hours=1))
    cli("site", fmt=fmt, start="00:00", end="00:15", options='[air]\nsource = "hrrr"\nfolder = "profiles"')
    assert Path("site.nc").exists() == (fmt == "netcdf")
    assert Path("site.met").exists() == (fmt == "met")
    assert Path("profiles/20221013T000000Z.csv").exists()


def test_missing_required_tile_falls_back_and_missing_hour_keeps_other_tables(
    archive, cli, monkeypatch, capsys
):
    add, chunks, calls = archive
    add(HOUR + pd.Timedelta(hours=1))
    add(HOUR + pd.Timedelta(hours=2))
    broken = next(url for url in chunks if "_01z" in url and "/800mb/TMP/" in url)
    del chunks[broken]
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    folder = Path("site-air")
    folder.mkdir()
    old = folder / "20221012T230000Z.csv"
    old.write_text("old data")
    with pytest.raises(SystemExit, match="2 missing"):
        cli("site", options='[air]\nsource = "hrrr"')
    assert Path("site.met").exists()
    assert not (folder / "20221013T010000Z.csv").exists()
    assert (folder / "20221013T020000Z.csv").exists()
    assert old.read_text() == "old data"
    assert any(url.endswith("hrrr.t01z.wrfprsf00.grib2.idx") for url, _ in calls)
    printed = capsys.readouterr().out
    assert "2022-10-13T01:00:00Z needs the full file" in printed
    assert "Missing HRRR hours: 2022-10-13T00:00:00Z, 2022-10-13T01:00:00Z" in printed
    assert old.name in printed


def test_cut_off_tile_is_retried_and_previous_downloads_are_reused(archive, cli, monkeypatch):
    add, chunks, calls = archive
    add(HOUR)
    add(HOUR + pd.Timedelta(hours=1))
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    monkeypatch.setattr(air, "sleep", lambda _: None)
    broken = next(url for url in chunks if "_01z" in url and "/800mb/TMP/" in url)
    complete = chunks[broken]
    chunks[broken] = complete[:-1]
    opts = '[air]\nsource = "hrrr"'
    with pytest.raises(SystemExit, match=r"2022-10-13T01:00:00Z 800mb TMP.*again to continue"):
        cli("site", options=opts, start="00:00", end="01:00", cleanup=True)
    assert Path("weather-read").read_text() == "cache"
    assert Path("site.met").exists()
    assert Path("site-air/20221013T000000Z.csv").exists()
    assert not Path("site-air/20221013T010000Z.csv").exists()
    assert not (Path("cache-hrrr/tiles") / broken.split(air.TILES + "/")[1]).exists()
    assert calls.count((broken, None)) == 3
    assert not any(url.startswith(air.GRIB) for url, _ in calls)
    chunks[broken] = complete
    calls.clear()
    cli("site", options=opts, start="00:00", end="01:00", cleanup=True)
    assert all("_00z" not in url for url, _ in calls)
    assert Path("site-air/20221013T010000Z.csv").exists()
    assert (Path("cache-hrrr/tiles") / broken.split(air.TILES + "/")[1]).is_file()


def test_pressure_height_and_moisture_checks(monkeypatch):
    p = np.array([1000, 750, 500, 50])
    monkeypatch.setattr(air, "LEVELS", tuple(p))
    z = 100 + 287.05 * 265 / 9.80665 * np.log(p[0] / p)
    rows = np.column_stack((z.round(1), p, [265] * 4, [60, 40, 10, 0]))
    vapor = 611.2 * np.exp(17.67 * (-8.15) / (243.5 - 8.15)) * rows[:, 3] / 100
    q = 0.622 * vapor / (p * 100 - 0.378 * vapor)
    water = np.dot(q[:-1] + q[1:], p[:-1] - p[1:]) * 100 / (2 * 9.80665)
    assert air.validate(HOUR, rows, water) == pytest.approx(water)
    with pytest.raises(air.AirError, match="row 3.*pressures must fall"):
        air.validate(HOUR, rows[[0, 2, 1, 3]], water)
    wrong_height = rows.copy()
    wrong_height[1, 0] += 300
    with pytest.raises(air.AirError, match="row 2.*layer thickness"):
        air.validate(HOUR, wrong_height, water)
    raised = rows.copy()
    raised[:, 0] += 5000
    with pytest.raises(air.AirError, match="row 1.*ground pressure"):
        air.validate(HOUR, raised, water)
    with pytest.raises(air.AirError, match=r"row 4.*limit is 0\.150 kg/m2"):
        air.validate(HOUR, rows, water * 1.04)


@pytest.mark.parametrize("hrrr_total, table_total, refused_limit", [
    (0.7, 0.75, None),
    (0.7, 1.0, 0.15),
    (20.0, 20.3, None),
    (20.0, 20.6, 0.40),
])
def test_column_water_uses_larger_of_absolute_and_relative_limits(hrrr_total, table_total, refused_limit):
    pressure = np.array([1000, 50])
    temperature = 280
    # With uniform specific humidity the column water is q times its pressure
    # span divided by gravity.
    q = table_total * 9.80665 / 95000
    vapor_pressure = q * pressure * 100 / (0.622 + 0.378 * q)
    saturation = 611.2 * math.exp(17.67 * 6.85 / (243.5 + 6.85))
    humidity = 100 * vapor_pressure / saturation
    scale = 287.05 * temperature * (1 + 0.608 * q) / 9.80665
    rows = np.column_stack((100 + scale * np.log(pressure[0] / pressure),
                            pressure, [temperature] * 2, humidity))
    if refused_limit is None:
        assert air.validate(HOUR, rows, hrrr_total) == pytest.approx(table_total)
    else:
        with pytest.raises(air.AirError, match="row 2") as error:
            air.validate(HOUR, rows, hrrr_total)
        assert f"column water is {table_total:.3f} kg/m2" in str(error.value)
        assert f"HRRR gives {hrrr_total:.3f} kg/m2" in str(error.value)
        assert f"The limit is {refused_limit:.3f} kg/m2" in str(error.value)


@pytest.mark.parametrize("extra_height, accepted", [(19, True), (60, False)])
def test_first_layer_thickness_tolerance(extra_height, accepted, monkeypatch):
    pressure = np.array([1000, 990, 900, 50])
    monkeypatch.setattr(air, "LEVELS", tuple(pressure))
    temperature = 265
    height = 100 + 287.05 * temperature / 9.80665 * np.log(pressure[0] / pressure)
    height[1:] += extra_height
    rows = np.column_stack((height.round(1), pressure, [temperature] * 4, np.zeros(4)))
    if accepted:
        assert air.validate(HOUR, rows, 0) == 0
    else:
        with pytest.raises(air.AirError, match="row 2.*layer thickness"):
            air.validate(HOUR, rows, 0)


@pytest.mark.parametrize("settings, reason", [
    ('source = "other"', 'source must be "hrrr"'),
    ('source = "hrrr"\nlabel = "other"', "Use source and optional folder"),
    ('source = "hrrr"\nfolder = "  "', "nonempty directory path"),
])
def test_config_errors_stop_before_weather(cli, settings, reason, capsys):
    with pytest.raises(SystemExit) as error:
        cli("site", options=f"[air]\n{settings}")
    assert error.value.code == 1
    assert reason in capsys.readouterr().err
    assert not Path("weather-read").exists()
    assert not Path("site.met").exists()


def test_folder_file_error_stops_before_weather(cli):
    Path("profiles").write_text("contents")
    with pytest.raises(SystemExit, match="Air folder is a file"):
        cli("site", options='[air]\nsource = "hrrr"\nfolder = "profiles"')
    assert not Path("weather-read").exists()
    assert Path("profiles").read_text() == "contents"


@pytest.mark.parametrize("fmt, folder", [("met", "site.met"), ("netcdf", "site.nc/profiles")])
def test_air_folder_conflicting_with_planned_weather_output(cli, fmt, folder):
    with pytest.raises(SystemExit, match="Air folder conflicts with weather output"):
        cli("site", options=f'[air]\nsource = "hrrr"\nfolder = "{folder}"', fmt=fmt)
    assert not Path("weather-read").exists()


def test_file_in_place_of_the_download_folder_stops_before_weather(cli):
    Path("cache-hrrr").write_text("contents")
    with pytest.raises(SystemExit, match="Folder for HRRR downloads is a file"):
        cli("site", options='[air]\nsource = "hrrr"')
    assert not Path("weather-read").exists()


def test_air_folder_under_file_stops_before_weather(cli):
    Path("parent-file").write_text("contents")
    with pytest.raises(SystemExit, match="Air folder is under a file"):
        cli("site", options='[air]\nsource = "hrrr"\nfolder = "parent-file/profiles"')
    assert not Path("weather-read").exists()


def test_site_outside_grid_stops_before_weather(cli):
    with pytest.raises(SystemExit, match="outside the HRRR grid"):
        cli("site", options='[air]\nsource = "hrrr"', latitude=85)
    assert not Path("weather-read").exists()


def test_missing_numcodecs_stops_before_weather(cli, monkeypatch):
    monkeypatch.setitem(sys.modules, "numcodecs", None)
    with pytest.raises(SystemExit, match="Install numcodecs"):
        cli("site", options='[air]\nsource = "hrrr"')
    assert not Path("weather-read").exists()


def test_grid_and_invalid_tile_size():
    point = air.grid_point(34.25, -89.87)
    assert (point.row, point.col) == (381, 1133)
    assert point.distance_m == pytest.approx(1016, abs=1)
    with pytest.raises(air.AirError, match="outside the HRRR grid"):
        air.grid_point(50, 10)
    with pytest.raises(ValueError, match="unsupported HRRR tile size"):
        air.tile_value(Blosc().encode(np.ones((150, 150), dtype="<f8")), 0, 0)


@pytest.mark.parametrize("bad_message", [None, "time", "level", "inventory", "cloud"])
def test_full_file_fallback_ranges_and_message_identity(archive, cli, monkeypatch, bad_message):
    import eccodes as ec

    _, chunks, calls = archive
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    monkeypatch.setattr(air, "LEVELS", (50,))
    monkeypatch.setattr(air, "sleep", lambda _: None)
    key = f"{air.GRIB}/hrrr.20221013/conus/hrrr.t00z.wrfprsf00.grib2"
    top = 50 + 287.05 * 280 * (1 + 0.608 * 0.001) / 9.80665 * math.log(1010 / 50)
    fields = [
        ("HGT", "surface", 50), ("PRES", "surface", 101000),
        ("TMP", "2 m above ground", 280), ("SPFH", "2 m above ground", .001),
        ("HGT", "50 mb", top), ("TMP", "50 mb", 280), ("SPFH", "50 mb", .001),
        ("PWAT", "entire atmosphere (considered as a single layer)", 96 / 9.80665),
        ("TCDC", "entire atmosphere", 8),
        ("DLWRF", "surface", 333),
    ]
    def grib_file(fault):
        messages, index = [], []
        offset = 0
        for i, (field, level, value) in enumerate(fields, start=1):
            handle = ec.codes_grib_new_from_samples("regular_ll_sfc_grib2")
            try:
                ec.codes_set(handle, "dataDate", 20221013)
                ec.codes_set(handle, "dataTime", 100 if fault == "time" and i == 5 else 0)
                category, number = {
                    "HGT": (3, 5), "PRES": (3, 0), "TMP": (0, 0), "SPFH": (1, 0),
                    "PWAT": (1, 3), "TCDC": (6, 1), "DLWRF": (5, 3),
                }[field]
                if fault == "cloud" and field == "TCDC":
                    number = 192
                ec.codes_set(handle, "parameterCategory", category)
                ec.codes_set(handle, "parameterNumber", number)
                if level == "2 m above ground":
                    ec.codes_set(handle, "typeOfLevel", "heightAboveGround")
                    ec.codes_set(handle, "level", 2)
                elif level == "50 mb":
                    ec.codes_set(handle, "typeOfLevel", "isobaricInhPa")
                    ec.codes_set(handle, "level", 75 if fault == "level" and field == "SPFH" else 50)
                elif field in ("PWAT", "TCDC"):
                    ec.codes_set(handle, "typeOfFirstFixedSurface", 200)
                ec.codes_set_values(handle, np.full(ec.codes_get(handle, "numberOfPoints"), value))
                raw = ec.codes_get_message(handle)
            finally:
                ec.codes_release(handle)
            messages.append(raw)
            stamp = "2022101301" if fault == "inventory" else "2022101300"
            index.append(f"{i}:{offset}:d={stamp}:{field}:{level}:anl:\n")
            offset += len(raw)
        chunks[key + ".idx"] = "".join(index).encode()
        return b"".join(messages), len(messages[0]), len(messages[-1])

    blob, first_size, last_size = grib_file(bad_message)
    grib_sessions = set()
    grib_lock = Lock()
    first_four = Barrier(4)
    range_requests = 0

    def fetch(url, span=None, *, session):
        nonlocal range_requests
        calls.append((url, span))
        if url == key:
            assert not session.trust_env
            with grib_lock:
                grib_sessions.add(session)
                range_requests += 1
                in_first_batch = range_requests <= 4
            if bad_message is None and in_first_batch:
                first_four.wait(timeout=10)
            first, last = span
            return blob[first:None if last is None else last + 1]
        return chunks.get(url)

    monkeypatch.setattr(air, "fetch", fetch)
    opts = '[air]\nsource = "hrrr"'
    table = Path("site-air/20221013T000000Z.csv")
    if bad_message:
        reason = {
            "time": "message date and hour do not match",
            "level": "SPFH is not at 50mb",
            "inventory": "inventory date and hour do not match",
            "cloud": "message is not for TCDC",
        }[bad_message]
        with pytest.raises(SystemExit, match=reason):
            cli("site", options=opts, start="00:00", end="00:00", fmt="met")
        assert not table.exists()
        assert Path("site.met").exists()
        blob, first_size, last_size = grib_file(None)

    cli("site", options=opts, start="00:00", end="00:00", fmt="met")
    assert table.exists()
    with Path("site-air/hours.csv").open() as f:
        assert next(csv.DictReader(f))["archive"] == "full file"
    assert (key, (0, first_size - 1)) in calls
    assert (key, (len(blob) - last_size, None)) in calls
    if bad_message is None:
        assert len(grib_sessions) == 4


@pytest.mark.parametrize("fmt", ["met", "netcdf"])
def test_all_hours_missing_reports_cause_and_writes_only_weather(archive, cli, fmt, capsys):
    with pytest.raises(SystemExit, match="Missing HRRR hours: 2022-10-13T00:00:00Z, 2022-10-13T01:00:00Z"):
        cli("site", options='[air]\nsource = "hrrr"', start="00:00", end="01:00", fmt=fmt)
    assert Path("weather-read").exists()
    assert not Path("site-air").exists()
    assert "hours written" not in capsys.readouterr().out
    if fmt == "met":
        assert Path("site.met").exists()
    else:
        from netCDF4 import Dataset

        with Dataset("site.nc") as ds:
            assert "air" not in ds.groups
            assert "air_temperature" in ds.variables


def test_air_files_and_downloads_follow_umask(archive, cli, monkeypatch):
    add, _, _ = archive
    add(HOUR)
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    previous = os.umask(0o027)
    try:
        cli("site", options='[air]\nsource = "hrrr"', start="00:00", end="00:00", fmt="met")
    finally:
        os.umask(previous)
    assert S_IMODE(Path("site.met").stat().st_mode) == 0o640
    files = [*Path("site-air").glob("*.csv"), *[p for p in Path("cache-hrrr").rglob("*") if p.is_file()]]
    assert len(files) > 2
    assert {S_IMODE(path.stat().st_mode) for path in files} == {0o640}


def test_long_run_reports_every_24_finished_hours(archive, cli, capsys):
    with pytest.raises(SystemExit, match="Missing HRRR hours"):
        cli("site", options='[air]\nsource = "hrrr"', start="00:00", end="23:01", fmt="met")
    out = capsys.readouterr().out
    assert "about 2 MB per hour from tiles (50 MB before cache reuse)" in out
    assert "24 of 25 hours finished." in out
    assert out.count("hours finished.") == 1


def test_tiles_use_12_thread_local_sessions_across_hours(archive, cli, monkeypatch):
    add, chunks, _ = archive
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    monkeypatch.setattr(air, "LEVELS", tuple(range(1000, 49, -25)))
    add(HOUR)
    add(HOUR + pd.Timedelta(hours=1))

    tallied = {}
    closed = []
    height_requests = 0
    lock = Lock()
    first_twelve = Barrier(12)
    real_close = air.requests.Session.close

    def fetch(url, span=None, *, session):
        nonlocal height_requests
        assert not session.trust_env
        first_height_batch = False
        with lock:
            tallied.setdefault(get_ident(), {}).setdefault(session, set()).add("_01z" in url)
            if "mb/HGT/" in url and "_00z" in url:
                height_requests += 1
                first_height_batch = height_requests <= 12
        if first_height_batch:
            first_twelve.wait(timeout=10)
        return chunks.get(url)

    def close(session):
        closed.append(session)
        return real_close(session)

    monkeypatch.setattr(air, "fetch", fetch)
    monkeypatch.setattr(air.requests.Session, "close", close)
    cli("site", options='[air]\nsource = "hrrr"', start="00:00", end="01:00", fmt="met")
    assert len(tallied) == 12 and all(len(sessions) == 1 for sessions in tallied.values())
    assert len(set(closed)) == 12
    assert any(hours == {False, True} for sessions in tallied.values() for hours in sessions.values())


def test_archive_keeps_height_temperature_and_moisture_at_their_pressure(archive, cli, monkeypatch):
    add, chunks, _ = archive
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    monkeypatch.setattr(air, "LEVELS", (1000, 700, 350, 50))
    add(HOUR)
    pressure = np.array([1010, 1000, 700, 350, 50])
    temperature = np.array([290, 289, 270, 240, 214])
    q = np.array([0.0032, 0.003, 0.0015, 0.0002, 0.000005], dtype="<f4").astype(float)
    # Independent reference: scale heights from the moist-air gas constant
    # and layer mass from pressure differences and the mean specific humidity.
    gas_constant = 287.05 * (1 + (461.5 / 287.05 - 1) * q)
    scale = gas_constant * temperature / 9.80665
    height = np.r_[50.0, 50 + np.cumsum((scale[:-1] + scale[1:]) / 2 * np.log(pressure[:-1] / pressure[1:]))]
    column_water = sum((q[:-1] + q[1:]) / 2 * (pressure[:-1] - pressure[1:]) * 100 / 9.80665)
    root = f"{air.TILES}/prs/20221013/20221013_00z_anl.zarr"
    for i, p in enumerate(pressure[1:], 1):
        level = f"{p}mb"
        for name, value in (("HGT", height[i]), ("TMP", temperature[i]), ("SPFH", q[i])):
            chunks[f"{root}/{level}/{name}/{level}/{name}/0.1"] = tile(value, "<f4")
    chunks[f"{root}/2m_above_ground/SPFH/2m_above_ground/SPFH/0.1"] = tile(q[0], "<f4")
    chunks[f"{root}/2m_above_ground/TMP/2m_above_ground/TMP/0.1"] = tile(temperature[0])
    level, name = air.WATER
    chunks[f"{root}/{level}/{name}/{level}/{name}/0.1"] = tile(column_water, "<f4")

    cli("site", options='[air]\nsource = "hrrr"', start="00:00", end="00:00", fmt="met")
    actual = pd.read_csv("site-air/20221013T000000Z.csv", comment="#").to_numpy()
    celsius = temperature - 273.15
    saturation = 611.2 * np.exp(17.67 * celsius / (243.5 + celsius))
    humidity = 100 * pressure * 100 / (0.622 / q + 0.378) / saturation
    expected = np.column_stack((height.astype("<f4").astype(float).round(1), pressure,
                                temperature, humidity.round(2)))
    np.testing.assert_array_equal(actual, expected)


def test_middle_level_below_cutoff_refuses_only_that_hour(archive, cli, monkeypatch, capsys):
    add, chunks, _ = archive
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    add(HOUR)
    add(HOUR + pd.Timedelta(hours=1))
    height_key = next(url for url in chunks if "_00z" in url and "/600mb/HGT/" in url)
    chunks[height_key] = tile(0, "<f4")
    with pytest.raises(SystemExit, match="1 rejected hour"):
        cli("site", options='[air]\nsource = "hrrr"', start="00:00", end="01:00", fmt="met")
    assert "2022-10-13T00:00:00Z: level 600 hPa" in capsys.readouterr().out
    assert not Path("site-air/20221013T000000Z.csv").exists()
    assert Path("site-air/20221013T010000Z.csv").exists()


@pytest.mark.parametrize("defect, reason", [
    ("group", "bad.nc. The file has no air group"),
    ("height", "Missing variables in the NetCDF air group: height"),
    ("middle", "missing pressure level 600 hPa"),
    ("top", "missing pressure level 50 hPa"),
    ("only-top", "missing pressure levels through 50 hPa"),
])
def test_converter_refuses_bad_air_before_writing_met(archive, cli, monkeypatch, defect, reason):
    add, _, _ = archive
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    if defect == "only-top":
        monkeypatch.setattr(air, "LEVELS", (50,))
    add(HOUR)
    cli("site", options='[air]\nsource = "hrrr"', start="00:00", end="00:00", fmt="netcdf")
    with xr.open_dataset("site.nc") as source:
        source.to_netcdf("bad.nc")
    if defect != "group":
        with xr.open_dataset("site.nc", group="air") as source:
            group = source.load()
        if defect == "height":
            group = group.drop_vars("height")
        else:
            row = 3 if defect == "middle" else -1
            for name, _, _ in air.NC_COLUMNS:
                group[name].values[0, row] = np.nan
        group.to_netcdf("bad.nc", group="air", mode="a")

    Path("bad.met").write_text("existing weather")
    monkeypatch.setattr(sys, "argv", ["convert_nc_to_met.py", "bad.nc", "--air", "exported"])
    with pytest.raises(SystemExit, match=reason):
        runpy.run_path(str(ROOT / "scripts/convert_nc_to_met.py"), run_name="__main__")
    assert Path("bad.met").read_text() == "existing weather"
    assert not Path("exported").exists()


def test_converter_problem_with_a_path_keeps_the_existing_met(archive, cli, monkeypatch):
    add, _, _ = archive
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    add(HOUR)
    cli("site", options='[air]\nsource = "hrrr"', start="00:00", end="00:00", fmt="netcdf")
    Path("site.met").write_text("existing weather")
    for source, folder, reason in (
        ("site.nc", "site.toml", "Air folder is a file"),
        ("other.nc", "exported", "Cannot read hourly air from other.nc. .*No such file"),
        ("site.toml", "exported", "Cannot read hourly air from site.toml. .*Unknown file format"),
    ):
        monkeypatch.setattr(sys, "argv", ["convert_nc_to_met.py", source, "-o", "site.met", "--air", folder])
        with pytest.raises(SystemExit, match=reason):
            runpy.run_path(str(ROOT / "scripts/convert_nc_to_met.py"), run_name="__main__")
    assert Path("site.met").read_text() == "existing weather"


@pytest.mark.parametrize("folder", ["cache", "cache/profiles"])
def test_air_output_inside_weather_temporary_is_accepted(archive, cli, folder, monkeypatch):
    add, _, _ = archive
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    add(HOUR)
    cli("site", options=f'[air]\nsource = "hrrr"\nfolder = "{folder}"', cleanup=True,
        start="00:00", end="00:00", fmt="met", temporary="cache/child/..")
    assert Path("weather-read").read_text() == "cache/child/.."
    assert (Path(folder) / "20221013T000000Z.csv").is_file()
    assert next(Path("cache-hrrr/tiles").rglob("0.1")).is_file()


def test_whole_archive_object_requires_http_200(monkeypatch):
    with requests.Session() as session:
        response = requests.Response()
        response.status_code = 206
        response._content = b"partial inventory\n"
        response._content_consumed = True
        monkeypatch.setattr(session, "get", lambda *_args, **_kwargs: response)
        with pytest.raises(ValueError, match="HTTP 206 for a whole object"):
            air.fetch(f"{air.GRIB}/file.idx", session=session)
        response.status_code = 200
        with pytest.raises(ValueError, match="did not say how long"):
            air.fetch(f"{air.GRIB}/file.idx", session=session)
        response.headers["Content-Length"] = "19"
        with pytest.raises(ValueError, match="incomplete download"):
            air.fetch(f"{air.GRIB}/file.idx", session=session)
        for headers in ({"Content-Length": "18"}, {"Transfer-Encoding": "chunked"}, {"Transfer-Encoding": "Chunked"}):
            response.headers = requests.structures.CaseInsensitiveDict(headers)
            assert air.fetch(f"{air.GRIB}/file.idx", session=session) == b"partial inventory\n"


@pytest.mark.parametrize("first", ["cached", "downloaded"])
def test_cut_off_inventory_is_fetched_again(tmp_path, monkeypatch, first):
    key = "hrrr.20221013/conus/hrrr.t00z.wrfprsf00.grib2.idx"
    complete = b"1:0:d=2022101300:HGT:surface:anl:\n2:50:d=2022101300:HGT:50 mb:anl:\n"
    partial = complete[:-10]
    cache = air.Cache(tmp_path)
    path = tmp_path / "grib" / key
    if first == "cached":
        path.parent.mkdir(parents=True)
        path.write_bytes(partial)
    responses = iter([complete] if first == "cached" else [partial, complete])
    monkeypatch.setattr(air, "fetch", lambda *_args, **_kwargs: next(responses))
    monkeypatch.setattr(air, "sleep", lambda _: None)
    try:
        air.grib_reader(cache, HOUR, POINT)
    finally:
        cache.close()
    assert path.read_bytes() == complete
    assert next(responses, None) is None


def test_complete_inventory_without_a_needed_field_means_a_missing_hour(tmp_path, monkeypatch):
    # The archive has such files in August and September 2014.
    monkeypatch.setattr(air, "fetch", lambda *_args, **_kwargs: b"1:0:d=2022101300:HGT:surface:anl:\n")
    cache = air.Cache(tmp_path)
    try:
        with pytest.raises(air.Unavailable):
            air.grib_reader(cache, HOUR, POINT)(*air.WATER)
    finally:
        cache.close()


@pytest.mark.parametrize("cloud, longwave", [(-1, 0), (101, -10)])
def test_invalid_cloud_and_sky_heat_are_blank(archive, cli, monkeypatch, cloud, longwave):
    add, chunks, _ = archive
    monkeypatch.setattr(air, "grid_point", lambda *_: POINT)
    add(HOUR, cloud=cloud)
    key = next(url for url in chunks if "/DLWRF/" in url)
    chunks[key] = tile(longwave)
    cli("site", options='[air]\nsource = "hrrr"', start="00:00", end="00:00", fmt="both")
    with Path("site-air/hours.csv").open() as f:
        metrics = next(csv.DictReader(f))
    assert metrics["hrrr_cloud_percent"] == ""
    assert metrics["hrrr_downwelling_longwave_w_m2"] == ""
    with xr.open_dataset("site.nc", group="air") as ds:
        assert np.isnan(ds.hrrr_cloud_percent.item())
        assert np.isnan(ds.hrrr_downwelling_longwave_w_m2.item())


def test_summary_skips_zero_water_references(capsys):
    diagnostics = {"table_water_kg_m2": 0.1, "hrrr_water_kg_m2": 0,
                   "hrrr_cloud_percent": 0, "met_temperature_c": np.nan}
    air.summarize(Path("air"), [air.Hour(HOUR, "tiles", np.empty((0, 4)), diagnostics)])
    assert "largest water difference unknown" in capsys.readouterr().out
