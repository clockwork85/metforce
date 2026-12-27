"""Wind at 2 m from the weather models: the HRRR source, its direction, and the roughness of the ground."""
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import xarray as xr
from numcodecs import Blosc

from metforce import air, defaults
from metforce.config import MetforceConfig
from metforce.logger_config import logger
from metforce.output import build_netcdf_dataset
from metforce.physics.wind import GROUND_ROUGHNESS, speed_at_2m
from metforce.processing import hrrr, nldas2

HOURS = pd.date_range("2022-10-13 00:00", periods=4, freq="h")
SITE = dict(latitude=34.25, longitude=-89.87)  # Grid north is 4.7 degrees clockwise from true north here.
TURN = 4.74
REQUIRED = SITE | dict(elevation=98, start_range="2022-10-13 00:00", end_range="2022-10-13 03:00")
WIND = {"wind_speed": {"source": "hrrr"}, "wind_direction": {"source": "hrrr"}}


@pytest.fixture
def archive(monkeypatch):
    """HRRR at 10 m, along the grid: 3 m/s from the west, 5 from the southwest, 5 from the north, then calm."""
    point, stored, calls = air.grid_point(**SITE), {}, []

    def url(hour, field, level="10m_above_ground"):
        return (f"{air.TILES}/sfc/{hour:%Y%m%d}/{hour:%Y%m%d_%H}z_anl.zarr/{level}/{field}/{level}/{field}"
                f"/{point.row // 150}.{point.col // 150}")

    def add(hour, value, *field):
        block = np.full((150, 150), 11, dtype="<f4")
        block[point.row % 150, point.col % 150] = value
        stored[url(hour, *field)] = Blosc().encode(block)

    for hour, u, v in zip(HOURS, (3, 3, 0, 0), (0, 4, -5, 0)):
        add(hour, u, "UGRD")
        add(hour, v, "VGRD")
        add(hour, 300, "DLWRF", "surface")

    def fetch(url, span=None, *, session):
        calls.append(url)
        return stored.get(url)

    monkeypatch.setattr(air, "fetch", fetch)
    monkeypatch.setattr(air, "sleep", lambda _: None)
    return SimpleNamespace(add=add, stored=stored, calls=calls, url=url, point=point)


def wind(folder, rows=HOURS, parameters=WIND, site=SITE, **settings):
    return hrrr.process_hrrr_data(parameters, rows, **site, tmp_data_folder=str(folder / "cache"), **settings)


def test_speed_is_at_two_meters_and_direction_from_true_north(archive, tmp_path):
    result = wind(tmp_path)
    assert list(result.columns) == ["wind_speed", "wind_direction"]
    assert result.wind_speed.tolist() == pytest.approx(np.array([3, 5, 5, 0]) * 0.52403, abs=1e-4)
    southwest = math.degrees(math.atan2(3, 4)) + 180
    assert result.wind_direction.tolist() == pytest.approx([270 + TURN, southwest + TURN, TURN, 0], abs=0.05)


@pytest.mark.parametrize("longitude, turn", [(-97.5, 0), (-77.93, 12.18), (-116.02, -11.53)])
def test_grid_north_is_the_direction_to_the_next_row(longitude, turn):
    # Measured on HRRR's map: the direction of a step to the north. The numbers agree with the positions in a real HRRR file.
    here = air.grid_point(38.0, longitude)
    radius, cone = 6371229.0, math.sin(math.radians(38.5))
    factor = radius * math.cos(math.radians(38.5)) * math.tan(math.pi / 4 + math.radians(38.5) / 2)**cone / cone

    def to_map(lat, lon):
        rho, angle = factor / math.tan(math.pi / 4 + math.radians(lat) / 2)**cone, cone * math.radians(lon + 97.5)
        return np.array([rho * math.sin(angle), -rho * math.cos(angle)])

    start = to_map(here.latitude, here.longitude)
    toward_north = to_map(here.latitude + 0.01, here.longitude) - start
    assert air.grid_north(here.longitude) == pytest.approx(-math.degrees(math.atan2(*toward_north)), abs=0.01)
    assert air.grid_north(longitude) == pytest.approx(turn, abs=0.01)


def test_between_hours_speed_is_on_a_line_and_direction_does_not_jump(archive, tmp_path):
    archive.add(HOURS[0], 1, "UGRD"), archive.add(HOURS[0], -10, "VGRD")
    archive.add(HOURS[1], -1, "UGRD"), archive.add(HOURS[1], -10, "VGRD")
    result = wind(tmp_path, pd.date_range(HOURS[0], HOURS[1], freq="30min"))
    assert result.wind_direction.tolist() == pytest.approx([354.3 + TURN, TURN, 5.7 + TURN], abs=0.05)
    archive.add(HOURS[2], 0, "UGRD"), archive.add(HOURS[2], 6, "VGRD")
    archive.add(HOURS[3], 0, "UGRD"), archive.add(HOURS[3], -6, "VGRD")
    turning = wind(tmp_path / "new", pd.date_range(HOURS[2], HOURS[3], freq="15min"))  # No false calm between two strong hours.
    assert turning.wind_speed.tolist() == pytest.approx([6 * 0.52403] * 5, abs=1e-4)


def test_only_what_is_asked_for_is_read(archive, tmp_path):
    result = wind(tmp_path, parameters={"wind_speed": {"source": "hrrr"}, "wind_direction": {"source": "nldas2"}})
    assert list(result.columns) == ["wind_speed"] and not any("DLWRF" in url for url in archive.calls)
    everything = wind(tmp_path / "new", parameters=WIND | {"downwelling_lwir": {"source": "hrrr"}})
    assert everything.downwelling_lwir.tolist() == [300] * 4
    assert set(hrrr.FIELDS) == set(defaults.hrrr_parameters)


@pytest.mark.parametrize("value", [None, np.nan, 9999, -10000])
def test_an_hour_without_wind_is_named_and_not_filled(archive, tmp_path, value):
    archive.stored.pop(archive.url(HOURS[1], "VGRD"))
    if value is not None:
        archive.add(HOURS[1], value, "VGRD")
    with pytest.raises(air.AirError, match=r"no wind for 1 of 4 hours: 2022-10-13T01:00:00Z\. Name another source under "
                                           r"\[parameters.wind_speed\] and \[parameters.wind_direction\]"):
        wind(tmp_path)


def test_only_the_missing_part_is_named(archive, tmp_path):
    del archive.stored[archive.url(HOURS[1], "VGRD")]
    with pytest.raises(air.AirError, match=r"no wind for 1 of 4 hours.*under \[parameters.wind_speed\] and") as error:
        wind(tmp_path, parameters=WIND | {"downwelling_lwir": {"source": "hrrr"}})
    assert "longwave" not in str(error.value) and "downwelling_lwir" not in str(error.value)


def test_a_date_without_hrrr_is_named(archive, tmp_path):
    with pytest.raises(air.AirError, match="wind from 2016-08-23T14:00:00Z on"):
        wind(tmp_path, pd.date_range("2016-08-23 13:00", periods=2, freq="h"))
    assert archive.calls == []


def test_the_full_file_is_used_when_a_tile_is_missing(archive, tmp_path, monkeypatch):
    del archive.stored[archive.url(HOURS[1], "VGRD")]
    monkeypatch.setattr(air, "grib_reader", lambda cache, hour, at: lambda *field: {"VGRD": 4.0}[field[1]])
    assert wind(tmp_path).wind_speed.tolist() == pytest.approx(np.array([3, 5, 5, 0]) * 0.52403, abs=1e-4)


@pytest.mark.parametrize("change, message", [({}, None), ({"uvRelativeToGrid": 0}, "not along the grid"),
                                             ({"scaledValueOfFirstFixedSurface": 80}, "not at 10m_above_ground"),
                                             ({"parameterNumber": 3}, "not for UGRD")])
def test_a_full_file_must_have_the_wind_that_is_expected(change, message):
    facts = dict(discipline=0, parameterCategory=2, parameterNumber=2, typeOfFirstFixedSurface=103,
                 scaleFactorOfFirstFixedSurface=0, scaledValueOfFirstFixedSurface=10, uvRelativeToGrid=1) | change
    ec = SimpleNamespace(codes_get_long=lambda message, key: facts[key])
    if message is None:
        return air.check_grib_field(ec, None, *air.WIND[0])
    with pytest.raises(ValueError, match=message):
        air.check_grib_field(ec, None, *air.WIND[0])


def settings(optional=None, **sources):
    parameters = {name: {"source": source} for name, source in sources.items()} or None
    return MetforceConfig(required=REQUIRED, optional=optional or {}, **({"parameters": parameters} if parameters else {}))


@pytest.mark.parametrize("value, meters", [("grass", 0.03), (" Low Crops ", 0.1), (0.34, 0.34), (0.5, 0.5), *GROUND_ROUGHNESS.items()])
def test_roughness_is_a_number_or_a_name(value, meters):
    assert settings({"wind_roughness": value}).optional.wind_roughness == meters


@pytest.mark.parametrize("value", ["forest", "", "0.05", 0, -0.03, 1.0, 30, True, float("nan"), None])
def test_a_roughness_that_cannot_be_used_is_refused(value):
    with pytest.raises(ValueError, match=r'wind_roughness.*"grass"'):
        settings({"wind_roughness": value})


def wind_sources(optional=None, **sources):
    parameters = settings(optional, **sources).parameters.parameters
    return [parameters[name]["source"] for name in WIND]


def test_hrrr_is_the_default_where_no_station_measured_the_wind():
    before = repr((defaults.default_met, defaults.default_met_grib))
    station, no_station = {"metfile": "station.xlsx"}, {"metfile": ""}
    assert wind_sources() == wind_sources(temperature="nldas2") == ["hrrr", "hrrr"]
    assert wind_sources(no_station) == wind_sources(no_station, temperature="nldas2") == ["hrrr", "hrrr"]
    assert wind_sources(station) == wind_sources(station, temperature="nldas2") == ["met", "met"]
    for named in ("nldas2", "hrrr", "met"):
        wanted = dict(wind_speed=named, wind_direction=named)
        assert wind_sources(**wanted) == wind_sources(station, **wanted) == [named, named]
        # Never the speed of one model with the direction of another one, unless both are named.
        assert wind_sources(wind_speed=named) == wind_sources(no_station, wind_direction=named) == [named, named]
        assert wind_sources(station, wind_speed=named) == [named, "met"]
        assert wind_sources(station, wind_direction=named) == ["met", named]
    assert wind_sources(wind_speed="nldas2", wind_direction="hrrr") == ["nldas2", "hrrr"]
    assert wind_sources() == ["hrrr", "hrrr"]
    assert repr((defaults.default_met, defaults.default_met_grib)) == before


def test_the_roughness_stays_the_same_without_a_setting():
    assert settings().optional.wind_roughness == 0.34
    assert speed_at_2m(10.0, 0.34) == pytest.approx(5.2403, abs=1e-4)
    assert [round(float(speed_at_2m(1.0, value)), 2) for value in GROUND_ROUGHNESS.values()] == [0.85, 0.79, 0.72, 0.65, 0.56, 0.46]


def test_a_roughness_beside_station_wind_gives_a_warning():
    said = []
    sink = logger.add(lambda message: said.append(str(message)), level="WARNING")
    try:
        settings({"metfile": "station.xlsx", "wind_roughness": "grass"})
        assert len(said) == 1 and "wind_roughness is not used" in said[0]
        settings({"metfile": "station.xlsx"})
        settings({"wind_roughness": "grass"}, wind_speed="hrrr")
        assert len(said) == 1
    finally:
        logger.remove(sink)


def test_nldas_wind_uses_the_roughness_too(tmp_path):
    path = tmp_path / "hour.nc"
    xr.Dataset({name: (("time", "lat", "lon"), [[[value]]]) for name, value in (("Wind_E", 3.0), ("Wind_N", 4.0))},
               coords={"time": [HOURS[0]], "lat": [34.2], "lon": [-89.9]}).to_netcdf(path)
    speeds = [nldas2.build_nldas2_df(["wind_speed"], {HOURS[0]: str(path)}, **SITE, **extra).wind_speed.iloc[0]
              for extra in ({}, {"wind_roughness": 0.03})]
    assert speeds == pytest.approx([5 * 0.52403, 5 * 0.72294], abs=1e-4)


@pytest.mark.parametrize("source, model", [("hrrr", "HRRR"), ("nldas2", "NLDAS-2")])
def test_the_netcdf_file_says_how_the_wind_was_made(source, model):
    data = pd.DataFrame({"wind_speed": [2.0, 3.0], "wind_direction": [10.0, 20.0]}, index=HOURS[:2])
    parameters = {name: {"source": source} for name in WIND}
    meta = REQUIRED | dict(elevation_m=55, wind_roughness_m=0.03)
    ds = build_netcdf_dataset(data, meta=meta, parameters=parameters)
    speed, direction = ds["wind_speed"].attrs, ds["wind_from_direction"].attrs
    assert model in speed["model"] and speed["cell_methods"] == direction["cell_methods"] == "time: point"
    assert speed["comment"].endswith("wind at 10 m with a roughness length of 0.03 m.") and speed["roughness_length_m"] == 0.03
    assert "10 m" not in direction["comment"] and ("true north" in direction["comment"]) == (source == "hrrr")
    parameters["wind_speed"] = {"source": source, "metadata": {"comment_replace": "Mine."}}
    assert build_netcdf_dataset(data, meta=meta, parameters=parameters)["wind_speed"].attrs["comment"] == "Mine."
    station = build_netcdf_dataset(data, meta=meta, parameters={"wind_speed": {"source": "met"}})
    assert "roughness_length_m" not in station["wind_speed"].attrs
