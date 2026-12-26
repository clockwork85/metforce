"""Output steps, sources that are not available, and settings that were changed without a message."""
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import xarray as xr
from numcodecs import Blosc

from metforce import air, defaults
from metforce.converters.nc_to_met import convert_nc_to_met
from metforce.logger_config import logger
from metforce.physics.solar_irradiance import decompose_shortwave
from metforce.processing import derived_data, nldas2
from metforce.processing.metstation import fill_in_missing_metdata
from metforce.processing.util import combine_hours, hours_within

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
def hrrr(monkeypatch):
    """A made-up HRRR: longwave of 300 W/m2 plus the hour, and wind along the grid from its north with as many m/s as the hour."""
    def fetch(url, span=None, *, session):
        hour, field = int(url.split("z_anl.zarr")[0][-2:]), url.split("/")[-2]
        return Blosc().encode(np.full((150, 150), {"DLWRF": 300.0 + hour, "UGRD": 0.0, "VGRD": -float(hour)}[field], dtype="<f4"))

    monkeypatch.setattr(air, "fetch", fetch)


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
        begin, end = pd.DatetimeIndex(file["time_bnds"].values[0])  # Half an hour on both sides of each hour.
        assert begin == pd.Timestamp(f"{DAY} {start}") - pd.Timedelta("30min") and end - begin == pd.Timedelta(step)


def test_the_netcdf_file_says_which_values_are_averages(command, archive):
    def methods(step, *names):
        command("14:00", "17:00", f'{NLDAS}\nfreq = "{step}"', sources(names, "nldas2") if names else "", station={})
        with xr.open_dataset("site.nc") as file:
            return {name: file[name].attrs["cell_methods"][6:] for name in file if "cell_methods" in file[name].attrs}, dict(
                file["precipitation_amount"].attrs)

    light = "surface_downwelling_shortwave_flux_in_air"
    split = ["surface_direct_along_beam_shortwave_flux_in_air", "surface_direct_downwelling_shortwave_flux_in_air",
             "surface_diffuse_downwelling_shortwave_flux_in_air"]
    station, rain = methods("1h")
    assert {station[name] for name in ["air_temperature", light, *split]} == {"mean"}
    assert station["precipitation_amount"] == "sum" and "ends at a whole hour" not in rain.get("comment", "")
    mixed, _ = methods("1h", "global_shortwave")  # The split belongs to the time of the total it comes from.
    assert {mixed[name] for name in [light, *split]} == {"point"} and mixed["air_temperature"] == "mean"
    nldas, rain = methods("1h", "temperature", "precipitation")
    assert nldas["air_temperature"] == "point" and nldas[light] == "mean"
    assert nldas["precipitation_amount"] == "sum" and "total of the hour that ends at a whole hour" in rain["comment"]
    two_hours, _ = methods("2h", "temperature", "global_shortwave")
    assert {two_hours[name] for name in ["air_temperature", light, *split]} == {"mean"}
    assert {two_hours[name] for name in ("solar_zenith_angle", "solar_azimuth_angle")} == {"point"}


@pytest.mark.parametrize("step", ["1h", "2h"])
def test_every_source_gives_the_value_at_the_time_of_its_row(command, archive, hrrr, step):
    # The rule of docs/What_Each_Row_Means.md. All sources describe the same weather: 10 degC plus the hour, and more sun until 18:00.
    hours = np.arange(288) / 12 - 2.5 / 60  # A reading is the average of the five minutes before its time.
    station = {"AirT_2M": 10 + hours, "PSP_Total": 600 - 50 * abs(hours - 18), "RH_2M": 60.0}
    names = ["temperature", "global_shortwave"]
    from_station = command("14:00", "17:00", f'freq = "{step}"', station=station)
    from_nldas = command("14:00", "17:00", f'{NLDAS}\nfreq = "{step}"', sources(names, "nldas2"), station=station)
    first = [14, 15, 16, 17] if step == "1h" else [14.5, 16.5]
    for rows in (from_station, from_nldas):
        assert rows["Temp"].to_numpy() == pytest.approx(np.array(first) + 10, abs=0.011)
        assert rows["Global"].to_numpy() == pytest.approx(600 - 50 * (18 - np.array(first)), abs=0.011)
        assert rows["Zenith"].tolist() == pytest.approx([67.95, 57.56, 49.04, 43.56][::int(step[0])], abs=0.02)  # From pvlib.
    for name in ("Direct", "Diffuse"):
        assert from_station[name].to_numpy() == pytest.approx(from_nldas[name].to_numpy(), abs=0.5)
    from_hrrr = command("14:00", "17:00", f'freq = "{step}"', sources(["downwelling_lwir", "wind_speed"], "hrrr"), station=station)
    assert from_hrrr["LWdwn"].to_numpy() == pytest.approx(300 + np.array(first), abs=0.011)
    assert from_hrrr["WndSpd"].to_numpy() == pytest.approx(0.52403 * np.array(first), abs=0.051)


@pytest.mark.parametrize("source, at_10m", [("hrrr", [14, 15]), ("nldas2", [26**0.5] * 2)])
def test_the_roughness_in_the_settings_reaches_the_files(command, archive, hrrr, source, at_10m):
    wind = sources(["wind_speed", "wind_direction"], source)
    for setting, factor, meters in (("", 0.52403, 0.34), ('wind_roughness = "grass"', 0.72295, 0.03), ("wind_roughness = 0.1", 0.65052, 0.1)):
        rows = command("14:00", "15:00", f"{NLDAS}\n{setting}", wind, station={})
        assert rows["WndSpd"].to_numpy() == pytest.approx(factor * np.array(at_10m), abs=0.051)
        with xr.open_dataset("site.nc") as file:
            assert file["wind_speed"].attrs["roughness_length_m"] == meters
            assert file["wind_speed"].to_numpy() == pytest.approx(factor * np.array(at_10m), abs=1e-3)
    if source == "hrrr":
        assert rows["WndDir"].tolist() == [4.7, 4.7]  # From HRRR's grid north.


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
    middle = (length - 1) / 2 if length == 2 else 0  # Two whole hours: the mean of both. Otherwise the row's own time.
    assert rows["Temp"].to_numpy() == pytest.approx(np.array(begin) + middle + 2.5 / 60, abs=0.011)
    assert rows["Precip"].to_numpy() == pytest.approx(0.25 * 12 * length)


def test_the_last_step_uses_what_the_station_has_and_all_of_nldas(command, archive):
    rows = command("15:00", "18:00", f'{NLDAS}\nfreq = "3h"', sources(["precipitation"], "nldas2"),
                   station={"AirT_2M": np.arange(217) / 12}, last_row="18:00")
    assert rows["Temp"].tolist() == pytest.approx([16.04, 17.79], abs=0.011)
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


@pytest.mark.parametrize("time, rain", [("17:00", [0, 0, 0]), ("17:10", [6, 0, 0]), ("17:30", [0, 6, 0])])
def test_rain_goes_to_the_nearest_row(command, time, rain):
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


@pytest.fixture
def warnings_of():
    """Runs a function and gives its result and its warnings."""
    def run(function, *arguments):
        messages = []
        sink = logger.add(lambda message: messages.append(message.record["message"]), level="WARNING")
        try:
            return function(*arguments), messages
        finally:
            logger.remove(sink)
    return run


@pytest.mark.parametrize("every, wet", [("1min", ["16:03", "16:31", "17:30"]), ("90s", ["16:03", "16:31:30", "17:30"]),
                                        ("5min", ["16:05", "16:35", "17:30"]), ("10min", ["16:10", "16:40", "17:30"]),
                                        ("1h", ["16:00", "17:00", "17:00"])])
@pytest.mark.parametrize("setting", ["5min", None])
@pytest.mark.parametrize("step", ["1h", "30min"])
def test_each_rain_reading_counts_once(warnings_of, every, wet, setting, step):
    readings = pd.date_range(DAY, f"{DAY} 23:59", freq=every)
    rain = sum(amount * (readings == pd.Timestamp(f"{DAY} {time}")) for amount, time in zip((1.0, 2.0, 3.0), wet))
    warmth = readings.hour + readings.minute / 60 + readings.second / 3600
    rows = pd.date_range(f"{DAY} 16:00", f"{DAY} 18:30", freq=step)
    table, messages = warnings_of(fill_in_missing_metdata, pd.DataFrame({"Rain": rain, "Temp": warmth}, index=readings),
                                  {"precipitation": "Rain", "temperature": "Temp"}, rows, setting or every, "time")
    by_half_hour = [1, 0, 5, 0, 0, 0] if every == "1h" else [1, 2, 0, 3, 0, 0]
    assert table["Rain"].tolist() == ([1, 5, 0] if step == "1h" else by_half_hour)
    if every == "1h" and setting is None:  # Only the readings themselves: nothing at half past.
        assert table["Temp"].dropna().to_dict() == {row: row.hour for row in rows if row.minute == 0}
    else:
        times = pd.date_range(DAY, f"{DAY} 23:59", freq=min(pd.Timedelta(every), pd.Timedelta(setting or every)))
        half = pd.Timedelta(step) / 2
        nearest = [times[(times > row - half) & (times <= row + half)] for row in rows]
        assert table["Temp"].tolist() == pytest.approx([(near - pd.Timestamp(DAY)).mean() / pd.Timedelta("1h") for near in nearest])
    assert messages == ([f"The station file usually has a reading every {pd.Timedelta(every)}, but metstation_freq is {setting}. "
                         "Precipitation uses the time in the file, and everything else the shorter of the two."]
                        if (setting or every) != every else [])


@pytest.mark.parametrize("times, step, rows", [(["15:00", "15:15", "15:30", "15:45", "16:00", "16:15", "16:30", "16:45", "16:55"], "5min", 12),
                                               (["14:00", "15:00", "16:00", "17:00", "18:30"], "30min", 6)])
def test_a_dry_file_with_a_short_last_interval(times, step, rows):
    readings = pd.DatetimeIndex([f"{DAY} {time}" for time in times])
    table = fill_in_missing_metdata(pd.DataFrame({"Rain": 0.0, "Temp": 20.0}, index=readings), {"precipitation": "Rain", "temperature": "Temp"},
                                    pd.date_range(f"{DAY} 16:00", periods=rows, freq=step), "5min", "time")
    assert table["Rain"].tolist() == [0] * rows and table["Temp"].to_numpy() == pytest.approx([20] * rows)


def test_rain_in_the_last_step_of_the_file_counts():
    rain = pd.DataFrame({"Rain": 1.0}, index=pd.date_range(f"{DAY} 15:00", f"{DAY} 16:12", freq="6min"))
    rows = pd.date_range(f"{DAY} 16:00", periods=3, freq="6min")
    assert fill_in_missing_metdata(rain, {"precipitation": "Rain"}, rows, "5min", "time")["Rain"].tolist() == [1, 1, 1]


def test_the_most_common_interval_is_used(warnings_of):
    # Three times 5 minutes, and twice 10 and 15 minutes: the middle one of these would be 10 minutes.
    readings = pd.Timestamp(DAY) + pd.to_timedelta([0, 5, 10, 15, 25, 35, 50, 65], unit="min")
    table, messages = warnings_of(fill_in_missing_metdata, pd.DataFrame({"Rain": 1.0}, index=readings), {"precipitation": "Rain"},
                                  pd.date_range(DAY, periods=2, freq="h"), "5min", "time")
    assert table["Rain"].tolist() == [7, 7] and len(messages) == 1 and "has 8 of" in messages[0]


@pytest.mark.parametrize("amount", [0.0, 1.0])
@pytest.mark.parametrize("every, end, setting", [("4min", "16:12", "5min"), ("2min", "16:14", "5min"), ("6min", "16:12", "5min"),
                                                 ("6min", "16:12", "6min")])
def test_a_last_reading_at_an_odd_time_counts(warnings_of, every, end, setting, amount):
    readings = pd.date_range(f"{DAY} 15:00", f"{DAY} {end}", freq=every).append(pd.DatetimeIndex([f"{DAY} 16:15"]))
    station = pd.DataFrame({"Rain": 0.0, "Temp": 20.0}, index=readings)
    station.iloc[-1] = [amount, 30.0]
    rows = pd.date_range(f"{DAY} 16:00", f"{DAY} 16:15", freq="5min")
    table, messages = warnings_of(fill_in_missing_metdata, station, {"precipitation": "Rain", "temperature": "Temp"}, rows, setting, "time")
    # Beside the regular reading of 16:14, the one at 16:15 is left out. If that loses rain, there is a warning.
    counts = every != "2min"
    assert table["Temp"].tolist() == [20, 20, 20, 30 if counts else 20]
    assert table["Rain"].tolist() == [0, 0, 0, amount * counts]
    assert any("of precipitation during the run" in message for message in messages) == (amount > 0 and not counts)


def test_blanks_in_a_last_reading_at_an_odd_time_are_filled(warnings_of):
    readings = pd.date_range(f"{DAY} 15:00", f"{DAY} 16:12", freq="4min").append(pd.DatetimeIndex([f"{DAY} 16:15"]))
    station = pd.DataFrame({"Rain": 1.0, "Temp": 20.0}, index=readings)
    station.iloc[-1] = np.nan
    table, _ = warnings_of(fill_in_missing_metdata, station, {"precipitation": "Rain", "temperature": "Temp"},
                           pd.date_range(f"{DAY} 16:00", f"{DAY} 16:15", freq="5min"), "4min", "time")
    assert table["Temp"].tolist() == [20] * 4 and table["Rain"].tolist() == [1, 1, 2, 1]


def test_an_odd_reading_between_slow_ones_stays_out_of_the_average(warnings_of):
    readings = pd.date_range(f"{DAY} 10:00", f"{DAY} 20:00", freq="2h").union([pd.Timestamp(f"{DAY} 15:00")])
    station = pd.DataFrame({"Rain": 0.0, "Temp": 10.0}, index=readings)
    station.loc[f"{DAY} 15:00"] = [3.0, 30.0]
    hours = hours_within(pd.date_range(f"{DAY} 12:00", f"{DAY} 18:00", freq="2h"))  # As the command does.
    table, messages = warnings_of(fill_in_missing_metdata, station, {"precipitation": "Rain", "temperature": "Temp"}, hours, "2h", "time")
    assert table["Temp"].tolist() == pytest.approx([10, np.nan] * 4, nan_ok=True) and table["Rain"].tolist() == [0] * 8
    assert any("has 3 of precipitation during the run, and the output has 0." in message for message in messages)


@pytest.mark.parametrize("calm, direction", [(0.2, 0.0), (5.0, np.nan)])
def test_the_last_row_has_a_wind_vector_too(calm, direction):
    readings = pd.date_range(f"{DAY} 15:00", f"{DAY} 16:12", freq="6min").append(pd.DatetimeIndex([f"{DAY} 16:14", f"{DAY} 16:15"]))
    station = pd.DataFrame({"Speed": 5.0, "From": 90.0}, index=readings)
    station.loc[f"{DAY} 16:14":, "From"] = [350.0, 10.0]
    rows = pd.date_range(f"{DAY} 16:00", f"{DAY} 16:15", freq="5min")
    last = fill_in_missing_metdata(station, {"wind_speed": "Speed", "wind_direction": "From"}, rows, "6min", "time", "vector", calm).iloc[-1]
    assert last["Speed"] == pytest.approx(5 * np.cos(np.radians(10)))
    assert (last["From"] + 180) % 360 - 180 == pytest.approx(direction, abs=1e-6, nan_ok=True)


def test_rain_at_the_edges_of_a_row_is_compared_correctly(warnings_of):
    # The reading at 14:30 belongs to the row of 14:00, and the one at 15:30 to the row of 15:00.
    station = pd.DataFrame({"Rain": 0.0}, index=pd.date_range(DAY, f"{DAY} 23:55", freq="5min"))
    station.loc[f"{DAY} 14:30"], station.loc[f"{DAY} 15:30"] = 2.0, 6.0
    table, messages = warnings_of(fill_in_missing_metdata, station, {"precipitation": "Rain"},
                                  pd.date_range(f"{DAY} 15:00", periods=1, freq="1h"), "5min", "time")
    assert table["Rain"].tolist() == [6] and messages == []


@pytest.mark.parametrize("rows, last", [(["00:00"], "00:55"), (["15:00", "16:00"], "16:55")])
def test_readings_after_the_last_row_do_not_disturb_the_wind_vector(rows, last):
    rows = pd.DatetimeIndex([f"{DAY} {row}" for row in rows], freq="h")
    station = pd.DataFrame({"Speed": 2.0, "From": 90.0}, index=pd.date_range(rows[0], f"{DAY} {last}", freq="5min"))
    station.loc[rows[-1] + pd.Timedelta("31min"):, "From"] = 270.0
    table = fill_in_missing_metdata(station, {"wind_speed": "Speed", "wind_direction": "From"}, rows, "5min", "time", "vector")
    assert table["Speed"].tolist() == pytest.approx([2] * len(rows)) and table["From"].tolist() == pytest.approx([90] * len(rows))


@pytest.mark.parametrize("hours", [1, 3])
@pytest.mark.parametrize("morning, afternoon, half_day, usual, in_file, in_rows", [("1min", "10min", "14:00", "1min", 6, 60),
                                                                                  ("10min", "1min", "21:00", "10min", 60, 6)])
def test_a_wrong_rain_total_is_reported(warnings_of, hours, morning, afternoon, half_day, usual, in_file, in_rows):
    # One interval cannot fit both halves of this file.
    change = pd.Timestamp(f"{DAY} {half_day}")
    readings = pd.date_range(DAY, change, freq=morning).append(pd.date_range(change, freq=afternoon, periods=61)[1:])
    if afternoon == "10min":
        readings = readings[readings.day == 13]
    def totals(start):
        table, messages = warnings_of(fill_in_missing_metdata, pd.DataFrame({"Rain": 1.0}, index=readings), {"precipitation": "Rain"},
                                      pd.date_range(start, periods=hours, freq="20min"), usual, "time")
        return table["Rain"].tolist(), [message[:message.index(". ") + 1] for message in messages]
    assert totals(change - pd.Timedelta("3h")) == ([in_rows / 3] * hours, [])
    assert totals(change + pd.Timedelta("10min")) == ([in_rows / 3] * hours, [
        f"The station file has {in_file * hours // 3} of precipitation during the run, and the output has {in_rows * hours // 3}."])


@pytest.mark.parametrize("amount", [1.0, 0.3, 0.01])
@pytest.mark.parametrize("wet, warns", [(49, True), (50, False)])
def test_filled_rain_is_reported_above_two_percent_of_the_file(warnings_of, wet, warns, amount):
    readings = pd.date_range(DAY, f"{DAY} 05:00", freq="1min").delete(2)  # Filling the missing one adds one amount.
    rain = pd.DataFrame({"Rain": (np.arange(len(readings)) < wet) * amount}, index=readings)
    table, messages = warnings_of(fill_in_missing_metdata, rain, {"precipitation": "Rain"}, pd.date_range(DAY, periods=4, freq="h"), "1min", "time")
    assert table["Rain"].sum() == pytest.approx((wet + 1) * amount) and len(messages) == warns


def test_a_gap_in_the_station_file_is_filled(command):
    readings = pd.date_range(DAY, f"{DAY} 23:55", freq="5min")
    readings = readings[(readings.hour != 17) | (readings.minute < 20)]
    rows = command("16:00", "18:00", station={"AirT_2M": readings.hour + readings.minute / 60}, rows=readings)
    assert rows["Temp"].to_numpy() == pytest.approx([16.04, 17.04, 18.04], abs=0.011) and (rows["Precip"] == 3).all()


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
