"""A station file supplies as many of the three sunlight columns as the configuration names."""
import runpy
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from metforce import defaults
from metforce.processing import derived_data

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def command(monkeypatch, tmp_path):
    """The real command on a made-up station file, for four hours of sun unless told otherwise."""
    monkeypatch.chdir(tmp_path)

    def run(columns, parameters="", hours=(17, 18, 19, 20)):
        Path("site.met").unlink(missing_ok=True)
        rows = pd.date_range("2022-10-13", "2022-10-13 23:55", freq="5min")
        values = dict(BP_mbar=1010.0, AirT_2M=15.0, RH_2M=60.0, Wind_Spd_2M=2.0, Wind_Dir_2M=180.0,
                      Precip_Tot=0.0, PIR_Flux=250.0) | columns
        station = pd.DataFrame(values, index=rows)
        units = pd.DataFrame([["u"] * len(values)], columns=station.columns, index=["units"])
        pd.concat([units, station]).to_excel("station.xlsx")
        Path("site.toml").write_text(f"""
[required]
latitude = 32.301
longitude = -90.872
elevation = 55
start_range = "2022-10-13 {hours[0]:02}:00"
end_range = "2022-10-13 {hours[-1]:02}:00"
[optional]
outfile = "site.met"
metfile = "station.xlsx"
{parameters}
""")
        monkeypatch.setattr(sys, "argv", ["metforce.py", "site.toml"])
        runpy.run_path(str(ROOT / "metforce.py"), run_name="__main__")
        lines = [line.split() for line in Path("site.met").read_text().splitlines()]
        header = next(line for line in lines if line[:1] == ["Day"])
        table = pd.DataFrame([line for line in lines if line[:1] == ["286"]], columns=header).astype(float)
        assert table["Hr"].tolist() == list(hours) and (table["Min"] == 0).all()
        names = [*SUNLIGHT, "zenith"]
        return table[[defaults.default_col_names[name] for name in names]].set_axis(names, axis=1)

    return run


SUNLIGHT = ["global_shortwave", "direct_shortwave", "diffuse_shortwave"]


def on_flat_ground(beam, sun):
    """The Direct column of a .met file for a measured beam, with its two decimals."""
    return pytest.approx((beam * np.cos(np.radians(sun.zenith))).to_numpy(), abs=0.07)


def met(*names):
    return "\n".join(f'[parameters.{name}]\nsource = "met"' for name in names)


def test_default_settings_split_the_measured_total(command, monkeypatch):
    methods, split = [], derived_data.decompose_shortwave
    monkeypatch.setattr(derived_data, "decompose_shortwave", lambda **k: methods.append(k["method"]) or split(**k))
    sun = command({"PSP_Total": 600.0})
    assert methods == ["dirindex"]
    assert (sun.global_shortwave == 600).all()
    assert (sun.direct_shortwave > 100).all() and (sun.diffuse_shortwave > 100).all()
    assert (sun.direct_shortwave + sun.diffuse_shortwave).to_numpy() == pytest.approx(600, abs=0.011)


def test_all_three_measured_columns_are_kept(command):
    sun = command({"PSP_Total": 600.0, "Direct": 700.0, "Diffuse": 90.0}, met(*SUNLIGHT))
    assert (sun.global_shortwave == 600).all() and (sun.diffuse_shortwave == 90).all()
    assert sun.direct_shortwave.to_numpy() == on_flat_ground(700, sun)


def test_negative_readings_become_zero(command):
    measured = command({"PSP_Total": -3.0, "Direct": -2.0, "Diffuse": -1.0}, met(*SUNLIGHT))
    assert (measured[SUNLIGHT] == 0).all(axis=None)
    assert (command({"PSP_Total": -3.0})[SUNLIGHT] == 0).all(axis=None)


@pytest.mark.parametrize(("measured", "column", "value"), [("direct", "Direct", 700.0), ("diffuse", "Diffuse", 90.0)])
def test_one_measured_part_is_kept_beside_a_calculated_one(command, measured, column, value):
    calculated = command({"PSP_Total": 600.0})
    sun = command({"PSP_Total": 600.0, column: value}, met(f"{measured}_shortwave"))
    other = {"direct": "diffuse", "diffuse": "direct"}[measured]
    if measured == "direct":
        assert sun.direct_shortwave.to_numpy() == on_flat_ground(value, sun)
    else:
        assert (sun.diffuse_shortwave == value).all()
    assert (sun[f"{other}_shortwave"] == calculated[f"{other}_shortwave"]).all()


@pytest.mark.parametrize("source", ["global_20%", "global_fraction", "global_coszenith"])
def test_a_fixed_split_beside_measured_direct_is_refused(command, source):
    settings = met("direct_shortwave") + f'\n[parameters.diffuse_shortwave]\nsource = "{source}"'
    with pytest.raises(ValueError, match="Beside a measured direct_shortwave"):
        command({"PSP_Total": 600.0, "Direct": 700.0}, settings)


def test_measured_diffuse_beside_a_fixed_share_of_direct(command):
    settings = met("diffuse_shortwave") + '\n[parameters.direct_shortwave]\nsource = "global_70%"'
    sun = command({"PSP_Total": 600.0, "Diffuse": 90.0}, settings)
    assert (sun.diffuse_shortwave == 90).all()
    assert sun.direct_shortwave.to_numpy() == pytest.approx(420, abs=0.011)


@pytest.mark.parametrize("split", [("global_80%", "global_20%"), ("global_coszenith", "global_coszenith")])
def test_a_fixed_split_has_no_beam_before_sunrise(command, split):
    """The sun is 2 degrees below the horizon at 12:00 and up at 14:00."""
    settings = "\n".join(f'[parameters.{part}_shortwave]\nsource = "{source}"' for part, source in zip(("direct", "diffuse"), split))
    sun = command({"PSP_Total": 25.0}, settings, hours=(12, 13, 14))
    assert sun.zenith[0] > 90 and sun.direct_shortwave[0] == 0 and sun.diffuse_shortwave[0] == 25
    assert sun.direct_shortwave[2] + sun.diffuse_shortwave[2] == pytest.approx(25, abs=0.011) and sun.direct_shortwave[2] > 0


def fixed_split(split, zenith):
    hours = pd.date_range("2022-10-13 17:00", periods=len(zenith), freq="h")
    station = pd.DataFrame({"global_shortwave": 600.0, "zenith": zenith}, index=hours)
    parameters = {name: {"source": "met"} for name in ("global_shortwave", "zenith")}
    parameters |= {"direct_shortwave": {"source": split, "fraction": 0.8}, "diffuse_shortwave": {"source": split}}
    return derived_data.process_global_data(parameters, hours, {"met": station})


@pytest.mark.parametrize("split", ["global_80%", "global_fraction", "global_coszenith"])
def test_a_fixed_split_at_the_horizon_and_without_a_sun_angle(split):
    sun = fixed_split(split, [40.0, 90.0, 120.0, np.nan])
    assert sun.direct_shortwave.iloc[0] > 100
    assert (sun.iloc[1:3] == [0, 600]).all(axis=None)
    assert sun.iloc[3].isna().any()
