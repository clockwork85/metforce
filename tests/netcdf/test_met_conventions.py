"""The .met file follows AdH: Direct is on flat ground, and AdH divides it by cos(zenith) itself."""
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from metforce.converters.nc_to_met import convert_nc_to_met
from metforce.defaults import default_col_names
from metforce.logger_config import logger
from metforce.output import build_netcdf_dataset, create_header, write_met_data, write_outputs
from metforce.physics.solar_irradiance import direct_on_flat_ground

ROOT = Path(__file__).resolve().parents[2]
ZENITH = [60.0, 80.0, 88.9, 95.0]
BEAM = [800.0, 500.0, 200.0, 30.0]
DIFFUSE = [100.0, 60.0, 5.0, 0.0]


def weather():
    time = pd.date_range("2022-10-18 13:00", periods=4, freq="h")
    flat = np.array(BEAM) * np.cos(np.radians(ZENITH)).clip(min=0)
    return pd.DataFrame({
        "day": time.day_of_year, "hour": time.hour, "minute": 0, "pressure": 1010.0, "temperature": 15.0,
        "relative_humidity": 50.0, "wind_speed": 2.0, "wind_direction": [350.0, 10.0, 90.0, 180.0],
        "visibility": -9.9, "aerosol": 10.0, "precipitation": 0.0, **{f"cloud_cover_{i}": 0.0 for i in range(1, 8)},
        "global_shortwave": flat + DIFFUSE, "direct_shortwave": BEAM, "diffuse_shortwave": DIFFUSE,
        "downwelling_lwir": 300.0, "zenith": ZENITH, "azimuth": 200.0,
    }, index=time)


def read_met(path):
    lines = path.read_text().splitlines()
    return pd.DataFrame([[float(x) for x in line.split()] for line in lines[5:]], columns=lines[3].split())


def adh_beam(met):
    """What AdH does with Direct: the beam from flat ground up to 89 degrees, at most 1367 W/m2."""
    return (met.Direct / np.cos(np.radians(met.Zenith))).where(met.Zenith < 89, 0).clip(upper=1367)


@pytest.fixture
def files(tmp_path):
    frame = weather()
    before = frame.copy()
    header = create_header("Site", 32.0, -90.0, 55.0, "2022-10-18 13:00", "2022-10-18 16:00", "1h")
    write_outputs(frame, outfile_met=tmp_path / "run.met", outfile_nc=tmp_path / "run.nc", output_format="both",
                  header=header, parameters={}, netcdf_meta={"latitude": 32.0, "longitude": -90.0, "elevation": 55.0})
    pd.testing.assert_frame_equal(frame, before)
    return tmp_path


def test_met_direct_is_on_flat_ground(files):
    met = read_met(files / "run.met")
    assert (met.Direct + met.Diffuse).to_numpy() == pytest.approx(met.Global.to_numpy(), abs=0.011)
    assert met.Direct.iloc[0] == 400 and met.Direct.iloc[3] == 0
    assert adh_beam(met).to_numpy() == pytest.approx([800, 500, 200, 0], rel=2e-3)


def test_netcdf_keeps_the_beam_and_converts_to_the_same_met_file(files):
    with xr.open_dataset(files / "run.nc") as ds:
        assert ds["surface_direct_along_beam_shortwave_flux_in_air"].values == pytest.approx(BEAM)
        horizontal = ds["surface_direct_downwelling_shortwave_flux_in_air"]
        assert horizontal.values == pytest.approx([400, 86.82, 3.84, 0], abs=0.01) and horizontal.units == "W m-2"
    converted = read_met(convert_nc_to_met(files / "run.nc", files / "converted.met"))
    pd.testing.assert_frame_equal(converted, read_met(files / "run.met"))


def test_direct_without_the_sun_angle_is_refused(tmp_path):
    with pytest.raises(ValueError, match="zenith"):
        write_outputs(weather().drop(columns="zenith"), outfile_met=tmp_path / "run.met", outfile_nc=None, header="", parameters={})
    assert not (tmp_path / "run.met").exists()


def test_older_netcdf_without_direct_on_flat_ground_still_converts(files):
    with xr.open_dataset(files / "run.nc") as ds:
        ds.drop_vars("surface_direct_downwelling_shortwave_flux_in_air").to_netcdf(files / "older.nc")
    pd.testing.assert_frame_equal(read_met(convert_nc_to_met(files / "older.nc")), read_met(files / "run.met"))


@pytest.mark.parametrize(("name", "problem"), [
    ("precipitation_amount", "no column"), ("precipitation_amount", "one missing value"),
    ("solar_zenith_angle", "no column"), ("solar_zenith_angle", "one missing value"),
    ("surface_direct_downwelling_shortwave_flux_in_air", "one missing value"),
])
def test_an_incomplete_netcdf_is_refused(files, name, problem):
    with xr.open_dataset(files / "run.nc") as ds:
        ds = ds.drop_vars(name) if problem == "no column" else ds.assign({name: ds[name].where(ds.time != ds.time[1])})
        ds.to_netcdf(files / "incomplete.nc")
    done = subprocess.run([sys.executable, "scripts/convert_nc_to_met.py", str(files / "incomplete.nc")],
                          cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 1 and name in done.stderr and "Traceback" not in done.stderr
    assert not (files / "incomplete.met").exists()


def test_direct_on_flat_ground_without_a_sun_angle_is_unknown():
    assert np.isnan(direct_on_flat_ground(pd.Series([700.0]), pd.Series([np.nan]))[0])


@pytest.mark.parametrize(("step", "warnings"), [("30min", 0), ("1h", 0), ("3h", 1)])
def test_steps_too_long_for_adh_give_a_warning(tmp_path, step, warnings):
    frame = weather().set_axis(pd.date_range("2022-10-18 12:00", periods=4, freq=step))
    messages = []
    sink = logger.add(messages.append, level="WARNING")
    write_met_data(frame, str(tmp_path / "run.met"), header="", parameters={})
    logger.remove(sink)
    assert sum("AdH" in message for message in messages) == warnings


def test_netcdf_from_met_labels_has_direct_on_flat_ground():
    ds = build_netcdf_dataset(weather().rename(columns=default_col_names), meta={})
    assert ds["surface_direct_downwelling_shortwave_flux_in_air"].values == pytest.approx([400, 86.82, 3.84, 0], abs=0.01)
