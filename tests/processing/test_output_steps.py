"""Output steps, sources that are not available, and settings that were changed without a message."""
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import xarray as xr

from metforce import defaults
from metforce.converters.nc_to_met import convert_nc_to_met
from metforce.physics.solar_irradiance import decompose_shortwave
from metforce.processing import derived_data, nldas2
from metforce.processing.util import combine_hours

ROOT = Path(__file__).resolve().parents[2]
DAY = "2022-10-13"
FROM_NLDAS = [name for name, settings in defaults.default_met_grib.items()
              if settings["source"] == "nldas2"] + ["downwelling_lwir"]
STATION = dict(BP_mbar=1010.0, AirT_2M=15.0, RH_2M=60.0, Wind_Spd_2M=2.0, Wind_Dir_2M=180.0,
               Precip_Tot=0.25, PIR_Flux=250.0, PSP_Total=600.0)


def sources(names, source):
    return "".join(f'[parameters.{name}]\nsource = "{source}"\n' for name in names)


@pytest.fixture
def archive(monkeypatch):
    """A made-up NLDAS-2: 10 degC plus the hour, 1 mm of rain an hour, and wind from both sides of north."""
    archive_hours = SimpleNamespace(without_file=[], without_rain=[])

    def search_data(temporal, **kwargs):
        start, end = map(pd.Timestamp, temporal)
        return [hour for hour in pd.date_range(start.ceil("h"), end, freq="h") if hour.hour not in archive_hours.without_file]

    def download(hours, folder):
        assert Path(folder).resolve() == Path("downloads").resolve()  # Never the default folder, which has real files.
        paths = [Path(folder) / f"NLDAS_FORA0125_H.A{hour:%Y%m%d.%H%M}.020.nc" for hour in hours]
        for hour, path in zip(hours, paths):
            values = dict(Tair=283.15 + hour.hour, PSurf=101000.0, Qair=0.006, Wind_E=-(-1.0) ** hour.hour, Wind_N=-5.0,
                          SWdown=600.0 - 50.0 * abs(hour.hour - 18), LWdown=300.0, Rainf=np.nan if hour.hour in archive_hours.without_rain else 1.0)
            xr.Dataset({name: (("time", "lat", "lon"), [[[value]]]) for name, value in values.items()},
                       coords={"time": [hour], "lat": [34.2], "lon": [-89.9]}).to_netcdf(path)
        return paths

    monkeypatch.setattr(nldas2, "_earthaccess_login", lambda: None)
    monkeypatch.setattr(nldas2.ea, "search_data", search_data)
    monkeypatch.setattr(nldas2.ea, "download", download)
    return archive_hours


@pytest.fixture
def command(monkeypatch, tmp_path):
    """The real command. Returns the rows of its .met file, with their time as the index."""
    monkeypatch.chdir(tmp_path)

    def run(start, end, optional="", parameters="", station=None, last_row="23:55", every="5min", rows=None):
        Path("site.met").unlink(missing_ok=True)
        if station is not None:
            table = pd.DataFrame(STATION | station, index=pd.date_range(DAY, f"{DAY} {last_row}", freq=every) if rows is None else rows)
            units = pd.DataFrame([["u"] * table.shape[1]], columns=table.columns, index=["units"])
            pd.concat([units, table]).to_excel("station.xlsx")
            optional += '\nmetfile = "station.xlsx"'
        Path("site.toml").write_text(f"""
[required]
latitude = 34.25
longitude = -89.87
elevation = 98
start_range = "{DAY} {start}"
end_range = "{DAY} {end}"
[optional]
outfile = "site.met"
tmp_grib_folder = "downloads"
{optional}
{parameters}
""")
        monkeypatch.setattr(sys, "argv", ["metforce.py", "site.toml"])
        runpy.run_path(str(ROOT / "metforce.py"), run_name="__main__")
        lines = [line.split() for line in Path("site.met").read_text().splitlines()]
        header = next(line for line in lines if line[:1] == ["Day"])
        table = pd.DataFrame([line for line in lines if line[:1] == ["286"]], columns=header).astype(float)
        table.index = [f"{int(hour):02}:{int(minute):02}" for hour, minute in zip(table["Hr"], table["Min"])]
        return table

    return run


NLDAS = "pull_nldas2 = true"


@pytest.mark.parametrize("method", ["pvlib_dirindex", "pvlib_dirint"])
def test_a_single_hour_has_a_direct_beam(command, method):
    split = sources(["direct_shortwave", "diffuse_shortwave"], method)
    alone = command("18:00", "18:00", parameters=split, station={}).iloc[0]
    among_others = command("17:00", "19:00", parameters=split, station={}).loc["18:00"]
    assert alone["Direct"] == pytest.approx(among_others["Direct"], rel=0.1) and alone["Direct"] > 200
    assert alone["Direct"] + alone["Diffuse"] == pytest.approx(600, abs=0.2)


@pytest.mark.parametrize("method", ["dirindex", "dirint"])
def test_only_an_hour_without_neighbors_uses_the_setting_for_it(method):
    def direct(sunlight, zenith=40.0, **settings):
        hours = pd.date_range(f"{DAY} 15:00", periods=len(sunlight), freq="h")
        split = decompose_shortwave(pd.Series(sunlight, hours), pd.Series(zenith, hours), method,
                                    latitude=34.25, longitude=-89.87, elevation_m=98, **settings)
        return split["direct_shortwave"].tolist()

    mixed = [200.0, 600.0, 300.0, np.nan, 600.0, np.nan]
    result, with_neighbors, without = direct(mixed), direct(mixed[:3]), direct(mixed, use_delta_kt_prime=False)
    assert result[1] == with_neighbors[1] and abs(result[1] - without[1]) > 5
    assert result[4] == without[4] > 200
    assert direct([np.nan, 60.0, np.nan], zenith=87.0)[1] > 100  # The last angle for which the model gives a beam.
    assert direct([np.nan, 0.0, np.nan])[1] == 0


def test_long_steps_use_every_hour(command, archive):
    settings = sources(FROM_NLDAS, "nldas2")
    hours = command("14:00", "19:00", NLDAS, settings)
    steps = command("14:00", "18:00", NLDAS + '\nfreq = "2h"', settings)
    assert steps.index.tolist() == ["14:00", "16:00", "18:00"]
    assert steps["Temp"].tolist() == [24.5, 26.5, 28.5] and (steps["Precip"] == 2).all()
    assert (np.cos(np.radians(steps["WndDir"])) > 0.9999).all()  # The mean of 349 and 11 degrees is north.
    for name in ("Global", "Direct", "Diffuse"):
        first_hours, second_hours = hours[name].iloc[::2].to_numpy(), hours[name].iloc[1::2].to_numpy()
        assert steps[name].to_numpy() == pytest.approx((first_hours + second_hours) / 2, abs=0.011)
    assert steps["Zenith"].tolist() == hours["Zenith"].iloc[::2].tolist()
    assert (steps["Direct"] + steps["Diffuse"]).to_numpy() == pytest.approx(steps["Global"].to_numpy(), abs=0.011)
    written, converted = (Path(path).read_text().splitlines()[3:] for path in ("site.met", convert_nc_to_met("site.nc", "converted.met")))
    assert converted == written


@pytest.mark.parametrize("start, step", [("14:00", "1h"), ("14:00", "2h"), ("15:00", "3h")])
def test_one_step_alone_is_written_to_both_files(command, archive, start, step):
    rows = command(start, start, f'{NLDAS}\nfreq = "{step}"', sources(FROM_NLDAS, "nldas2"))
    assert rows.index.tolist() == [start] and rows["Precip"].iloc[0] == int(step[0])
    with xr.open_dataset("site.nc") as file:
        assert file["time_bnds"].values[0, 1] - file["time_bnds"].values[0, 0] == pd.Timedelta(step)


def test_a_missing_hour_stops_the_run(command, archive):
    archive.without_file.append(15)
    with pytest.raises(ValueError, match=r"no file for 2022-10-13 15:00 UTC \(1 missing"):
        command("14:00", "16:00", NLDAS + '\nfreq = "2h"', sources(FROM_NLDAS, "nldas2"))
    with pytest.raises(ValueError, match=r"no file for 2022-10-13 15:00 UTC \(1 missing"):
        command("14:00", "14:00", NLDAS + '\nfreq = "2h"', sources(["precipitation"], "nldas2"), station={}, last_row="14:00")


@pytest.mark.parametrize("step", ["1h", "2h"])
def test_a_missing_value_in_a_file_stops_the_run(command, archive, step):
    archive.without_rain.append(17)
    with pytest.raises(ValueError, match="no value at 2022-10-13 17:00 UTC for precipitation"):
        command("16:00", "18:00", f'{NLDAS}\nfreq = "{step}"', sources(FROM_NLDAS, "nldas2"))


@pytest.mark.parametrize("start, hours, name", [("16:30", 1, "temperature"), ("16:00", 0.5, "temperature"),
                                                ("15:00", 1.5, "precipitation"), ("15:00", 2.5, "precipitation"),
                                                ("15:00", 0.75, "precipitation"), ("16:30", 0.5, "precipitation")])
def test_steps_that_nldas_cannot_fill_are_refused(command, archive, start, hours, name):
    with pytest.raises(ValueError, match=f"starts at {start} with steps of {hours} h.*another source for {name}"):
        command(start, "20:00", f'{NLDAS}\nfreq = "{hours * 60:g}min"', sources([name], "nldas2"), station={})


def test_nldas_rain_beside_a_faster_station(command, archive):
    rows = command("15:00", "16:30", NLDAS + '\nfreq = "30min"', sources(["precipitation"], "nldas2"), station={})
    assert rows["Precip"].tolist() == [1, 0, 1, 0]


@pytest.mark.parametrize("name, column, values", [("wind_speed", "WndSpd", [2.7, 2.7]), ("wind_direction", "WndDir", [348.7, 11.3])])
def test_one_wind_column_from_each_source(command, archive, name, column, values):
    rows = command("17:00", "18:00", NLDAS, sources([name], "nldas2"), station={})
    assert rows[column].tolist() == values


@pytest.mark.parametrize("start, step, times", [("17:30", "1h", ["17:30", "18:30", "19:30"]), ("17:00", "2h", ["17:00", "19:00"]),
                                                ("17:10", "30min", ["17:10", "17:40"]), ("17:30", "90min", ["17:30", "19:00"]),
                                                ("16:30", "90min", ["16:30"])])
def test_station_steps_begin_at_the_first_output_time(command, start, step, times):
    minutes = np.arange(288) * 5.0
    rows = command(start, times[-1], f'freq = "{step}"', station={"AirT_2M": minutes / 60})
    length = pd.Timedelta(step) / pd.Timedelta("1h")
    begin = [int(time[:2]) + int(time[3:]) / 60 for time in times]
    assert rows.index.tolist() == times
    assert rows["Temp"].to_numpy() == pytest.approx(np.array(begin) + length / 2 - 2.5 / 60, abs=0.011)
    assert rows["Precip"].to_numpy() == pytest.approx(0.25 * 12 * length)


def test_the_last_step_uses_what_the_station_has_and_all_of_nldas(command, archive):
    rows = command("15:00", "18:00", f'{NLDAS}\nfreq = "3h"', sources(["precipitation"], "nldas2"),
                   station={"AirT_2M": np.arange(217) / 12}, last_row="18:00")
    assert rows["Temp"].tolist() == pytest.approx([16.46, 18.0], abs=0.011)
    assert rows["Precip"].tolist() == [3, 3]


@pytest.mark.parametrize("odd", ["01:30", "01:31", "18:31"])
def test_a_station_that_reads_at_half_past(command, odd):
    readings = pd.date_range(f"{DAY} 00:30", periods=24, freq="h").to_series()
    readings.iloc[int(odd[:2])] = pd.Timestamp(f"{DAY} {odd}")
    station = {"AirT_2M": np.arange(24.0), "Precip_Tot": np.where(np.arange(24) == 18, 5.0, 0.0)}
    rows = command("17:30", "19:30", 'metstation_freq = "1h"', station=station, rows=pd.DatetimeIndex(readings))
    assert rows["Temp"].to_numpy() == pytest.approx([17, 18, 19], abs=0.03)
    assert rows["Precip"].to_numpy() == pytest.approx([0, 5, 0], abs=0.1)  # The odd reading counts too.


@pytest.mark.parametrize("start, end, values", [("16:00", "19:00", [16, 21.98, 20.49, 19]), ("16:30", "18:30", [21.98, 20.49, 19])])
def test_an_hourly_station_with_an_early_and_a_missing_reading(command, start, end, values):
    readings = pd.date_range(DAY, periods=24, freq="h").to_series()
    readings.iloc[17] = pd.Timestamp(f"{DAY} 16:59")
    readings = pd.DatetimeIndex(readings.drop(pd.Timestamp(f"{DAY} 18:00")))
    temperature = np.where(readings.minute == 59, 22.0, readings.hour)
    rows = command(start, end, 'metstation_freq = "1h"', station={"AirT_2M": temperature}, rows=readings)
    assert rows["Temp"].to_numpy() == pytest.approx(values, abs=0.011)


@pytest.mark.parametrize("before, after", [("30", "00"), ("00", "30")])
def test_a_station_that_changes_its_reading_times(command, before, after):
    readings = pd.date_range(f"{DAY} 00:{before}", periods=14, freq="h").append(pd.date_range(f"{DAY} 14:{after}", periods=10, freq="h"))
    station = {"AirT_2M": readings.hour + readings.minute / 60, "Precip_Tot": np.where(readings.hour == 18, 5.0, 0.0)}
    rows = command(f"17:{after}", f"19:{after}", 'metstation_freq = "1h"', station=station, rows=readings)
    assert rows["Temp"].tolist() == [hour + int(after) / 60 for hour in (17, 18, 19)] and rows["Precip"].tolist() == [0, 5, 0]


@pytest.mark.parametrize("time, rain", [("17:10", [0, 0, 0]), ("17:30", [0, 6, 0])])
def test_rain_stays_in_its_own_step(command, time, rain):
    readings = pd.date_range(DAY, f"{DAY} 23:50", freq="10min")
    station = {"Precip_Tot": np.where(readings.strftime("%H:%M") == time, 6.0, 0.0)}
    rows = command("17:15", "17:45", 'metstation_freq = "10min"\nfreq = "15min"', station=station, rows=readings)
    assert rows["Precip"].tolist() == rain


@pytest.mark.parametrize("cadence, start, step, moved, lost, wet, rain", [
    ("10min", "17:15", "15min", {"17:20": "17:21"}, [], ["17:30"], 0),  # The only reading of the run is late.
    ("10min", "17:15", "15min", {"17:20": "17:15"}, [], ["17:20", "17:30"], 3),  # It is early, at the start of the run.
    ("1h", "17:30", "1h", {}, ["17:30"], ["18:30"], 3),  # The run is inside a gap between 0 and 6 mm.
])
def test_one_row_equals_the_same_row_of_a_longer_run(command, cadence, start, step, moved, lost, wet, rain):
    regular = pd.date_range(f"{DAY} 00:{'30' if cadence == '1h' else '00'}", f"{DAY} 23:50", freq=cadence)
    table = pd.Series(6.0 / len(wet) * regular.strftime("%H:%M").isin(wet), regular.strftime("%H:%M")).drop(lost)
    readings = pd.DatetimeIndex([f"{DAY} {moved.get(time, time)}" for time in table.index])
    settings = f'metstation_freq = "{cadence}"\nfreq = "{step}"'
    alone, longer = (command(start, end, settings, station={"Precip_Tot": table.to_numpy()}, rows=readings)["Precip"].iloc[0]
                     for end in (start, "18:30"))
    assert alone == longer == pytest.approx(rain, abs=0.01)


def test_a_change_of_reading_times_after_the_run_does_not_matter(command):
    readings = pd.date_range(f"{DAY} 00:00", f"{DAY} 06:00", freq="h").append(pd.date_range(f"{DAY} 06:30", f"{DAY} 22:30", freq="h"))
    rain = {"Precip_Tot": np.where(np.arange(len(readings)) == 6, 6.0, 0.0)}
    assert command("05:30", "05:30", 'metstation_freq = "1h"', station=rain, rows=readings)["Precip"].tolist() == [6]


def test_a_gap_in_the_station_file_is_filled(command):
    readings = pd.date_range(DAY, f"{DAY} 23:55", freq="5min")
    readings = readings[(readings.hour != 17) | (readings.minute < 20)]
    rows = command("16:00", "18:00", station={"AirT_2M": readings.hour + readings.minute / 60}, rows=readings)
    assert rows["Temp"].to_numpy() == pytest.approx([16.46, 17.46, 18.46], abs=0.011) and (rows["Precip"] == 3).all()


def test_a_slow_station_does_not_change_the_hourly_values_of_other_sources(command, archive):
    names = [name for name in FROM_NLDAS if name != "pressure"]
    settings = f'{NLDAS}\nfreq = "6h"\nmetstation_freq = '
    slow = command("03:00", "15:00", settings + '"3h"', sources(names, "nldas2"),
                   station={"BP_mbar": 1000.0 + np.arange(8)}, every="3h")
    fast = command("03:00", "15:00", settings + '"5min"', sources(names, "nldas2"), station={"BP_mbar": 1003.0})
    assert slow["Press"].tolist() == [1001.5, 1003.5, 1005.5]
    assert slow["Temp"].tolist() == [15.5, 21.5, 27.5] and (slow["Precip"] == 6).all()
    assert slow["Direct"].to_numpy() == pytest.approx(fast["Direct"], rel=0.02) and slow["Direct"].max() > 100


def test_a_slow_station_alone(command):
    station = {"Wind_Dir_2M": [350.0, 10.0] * 4, "AirT_2M": np.arange(8.0), "RH_2M": 60.0, "PSP_Total": [0.0] * 5 + [400.0, 600.0, 300.0]}
    settings = 'metstation_freq = "3h"\nfreq = '
    steps = command("12:00", "18:00", settings + '"6h"', station=station, every="3h")
    readings = command("12:00", "21:00", settings + '"3h"', station=station, every="3h")
    assert (np.cos(np.radians(steps["WndDir"])) > 0.9999).all()
    assert steps["Temp"].tolist() == [4.5, 6.5] and (steps["Precip"] == 0.5).all()
    for name in ("Global", "Direct", "Diffuse"):
        assert steps[name].to_numpy() == pytest.approx(readings[name].to_numpy().reshape(2, 2).mean(axis=1), rel=0.05)
    assert steps["Direct"].iloc[1] > 100


def test_missing_hours_and_calm_wind_in_a_long_step():
    hours = pd.date_range(DAY, periods=6, freq="h")
    values = dict.fromkeys(defaults.default_met, 1.0) | {"wind_speed": [0.0, 0.0, 2.0, 2.0, 1.0, 1.0],
                                                         "wind_direction": [40.0, 50.0, 350.0, 30.0, 90.0, 90.0]}
    met_df = pd.DataFrame(values, index=hours)
    met_df.loc[hours[3:], ["temperature", "precipitation"]] = np.nan
    met_df.loc[hours[2], "zenith"] = np.nan
    steps = combine_hours(met_df, pd.date_range(DAY, periods=3, freq="2h"))
    assert steps["wind_direction"].tolist() == pytest.approx([40, 10, 90]) and steps["wind_speed"].tolist() == [0, 2, 1]
    assert steps["precipitation"].tolist()[:2] == [2, 1] and steps["temperature"].tolist()[:2] == [1, 1]
    assert steps.iloc[2][["temperature", "precipitation"]].isna().all()
    assert steps["zenith"].isna().tolist() == [False, True, False]  # Never the angle of a later hour.


@pytest.mark.parametrize("optional, parameters, reason, names", [
    ("", sources(FROM_NLDAS, "nldas2"), "pull_nldas2 is false", FROM_NLDAS),
    (NLDAS, sources(["temperature"], "nldas2"), "there is no station file", set(FROM_NLDAS) - {"temperature", "downwelling_lwir"}),
])
def test_a_source_that_is_not_available_is_named_before_any_download(command, monkeypatch, optional, parameters, reason, names):
    monkeypatch.setattr(nldas2, "_earthaccess_login", lambda: pytest.fail("a download was started"))
    with pytest.raises(ValueError, match=reason) as error:
        command("14:00", "16:00", optional, parameters)
    listed = str(error.value).split(reason)[1].split(".")[0]
    assert set(listed.strip(": ").split(", ")) == set(names)


def test_an_end_before_the_start_is_named(command):
    with pytest.raises(ValueError, match="no output time from start_range"):
        command("18:00", "17:00", station={})


@pytest.mark.parametrize("source", ["global_fraction", "global_coszenith"])
def test_a_share_of_zero_stays_zero(command, source):
    parameters = sources(["diffuse_shortwave", "direct_shortwave"], source) + "fraction = 0.0\n"
    rows = command("17:00", "18:00", parameters=parameters, station={})
    assert (rows[["Direct", "Diffuse"]] == [0, 600]).all(axis=None)


@pytest.mark.parametrize("direct, diffuse", [("pvlib_disc", "pvlib_erbs"), ("global_80%", "pvlib_disc"), ("pvlib_disc", "global_20%"),
                                             ("global_coszenith", "global_fraction")])
def test_two_calculations_for_the_sunlight_are_refused(command, direct, diffuse):
    parts = [sources(["direct_shortwave"], direct), sources(["diffuse_shortwave"], diffuse)]
    for parameters in ("".join(parts), "".join(reversed(parts))):
        with pytest.raises(ValueError, match="One calculation gives both parts"):
            command("17:00", "18:00", parameters=parameters, station={})


def test_a_fixed_share_of_diffuse_alone_is_refused(command):
    with pytest.raises(ValueError, match="direct_shortwave has no source"):
        command("17:00", "18:00", parameters=sources(["diffuse_shortwave"], "global_20%"), station={})


@pytest.mark.parametrize("name", ["direct_shortwave", "diffuse_shortwave"])
@pytest.mark.parametrize("method", ["DISC", "erbs", "dirint", "dirindex"])
def test_a_part_without_a_source_follows_the_other(command, monkeypatch, name, method):
    calls, split = [], derived_data.decompose_shortwave
    monkeypatch.setattr(derived_data, "decompose_shortwave",
                        lambda **k: calls.append((k["method"].lower(), k.get("use_delta_kt_prime", True))) or split(**k))
    command("17:00", "18:00", parameters=sources([name], f"pvlib_{method}"), station={})
    assert calls == [(method.lower(), True)]


def test_one_model_in_two_spellings(command):
    parameters = sources(["direct_shortwave"], "pvlib_DIRINT") + sources(["diffuse_shortwave"], "pvlib_dirint")
    assert (command("17:00", "18:00", parameters=parameters, station={})["Direct"] > 200).all()


def test_a_fixed_share_of_direct_alone_gives_both_parts(command):
    rows = command("17:00", "18:00", parameters=sources(["direct_shortwave"], "global_70%"), station={})
    assert (rows["Diffuse"] == 180).all()
