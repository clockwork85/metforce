import datetime
import os
from typing import Dict, List, Optional, Union, Tuple

import numpy as np
import pandas as pd
import pytz
from pandas.tseries.frequencies import to_offset

from metforce.data_types import Parameters
from metforce.logger_config import logger


# Function for Met Station data processing
def process_metstation_data(parameters: Parameters, metdata: Optional[pd.DataFrame],
                             date_range: pd.DatetimeIndex, metstation_freq: str, interp_method: Optional[str],
                            elevation: float | None = None) \
        -> Optional[pd.DataFrame]:

    if metdata is None:
        logger.debug("No met station data provided")
        return None

    # Optional: best-effort units sniff from the original Excel header+units rows
    met_key = {key: value["key"] for key, value in parameters.items() if value["source"] == "met"}

    try:
        if os.getenv("MF_UNITS_SNIFF") == "1":
            _mf = os.getenv("METFORCE_METFILE")
            if _mf:
                hdr = (
                    pd.read_excel(_mf, nrows=1, header=None)
                    .iloc[0]
                    .astype(str)
                    .tolist()
                )
                units_row = (
                    pd.read_excel(_mf, nrows=2, header=None)
                    .iloc[1]
                    .astype(str)
                    .tolist()
                )
                col_to_units: dict[str, str] = {}
                for p, k in met_key.items():
                    if k in hdr:
                        j = hdr.index(k)
                        col_to_units[k] = units_row[j] if j < len(units_row) else "?"
                if col_to_units:
                    logger.debug("[units] met columns → {}", col_to_units)
    except Exception as _e:
        logger.debug(
            "[units] best-effort units sniff failed: {}: {}", type(_e).__name__, _e
        )

    if metdata is not None:
        if interp_method is not None:
            metdata = fill_in_missing_metdata(metdata, met_key, date_range, metstation_freq, interp_method)
            logger.trace(f"{metdata[:10]=}")
            logger.trace(f"{metdata[-10:]=}")
        metstation_df = build_metstation_df(met_key, metdata, date_range)
        # Getting rid of negative irradiance values from the instruments the station has
        for column in ('global_shortwave', 'direct_shortwave', 'diffuse_shortwave'):
            if column in metstation_df:
                metstation_df.loc[metstation_df[column] < 0, column] = 0.0

        logger.trace(f"{metstation_df[:10]=}")
        logger.trace(f"{metstation_df[-10:]=}")
    elif met_key:
        raise ValueError("No met station data provided to pull met parameters from")
    else:
        metstation_df = None
    return metstation_df

def build_metstation_df(met_key: Dict[str, str], metdata: pd.DataFrame, date_range: List[datetime.datetime]) \
        -> pd.DataFrame:

    met_station_df = pd.DataFrame(index=date_range)

    for parameter, key in met_key.items():
        if key in metdata.columns:
            try:
                met_station_df[parameter] = metdata.loc[met_station_df.index, key]
            except KeyError as e:
                if "DatetimeIndex" in str(e):
                    logger.error(
                        "Time mismatch error: The time index in the dataframe does not match the time index you are trying to assign.")
                    logger.error(f"Met Data Start: {metdata.index.min()}, End: {metdata.index.max()}")
                    logger.error(f"Your Start: {met_station_df.index.min()}, End: {met_station_df.index.max()}")
                    logger.error(f"{metdata[:10]=}")
                    logger.error(f"{metdata[-10:]=}")
                else:
                    logger.error(f"Key error: The key '{key}' does not exist in the dataframe.")
                raise e
    return met_station_df

def _usual_interval(readings: pd.DatetimeIndex) -> pd.Timedelta | None:
    """The most common time between readings in the whole file, so that it does not depend on the hours of the run."""
    intervals = readings.sort_values().to_series().diff()
    intervals = intervals[intervals > pd.Timedelta(0)]
    return None if intervals.empty else intervals.mode().iloc[0]

def _warn_if_rain_changed(rain: pd.Series, steps: pd.Series, date_range: pd.DatetimeIndex, half: pd.Timedelta) -> None:
    """Warn if the rain in the output rows differs by more than 2% from the rain in the station file."""
    during_run = (rain.index > date_range[0] - half) & (rain.index <= date_range[-1] + half)
    in_file, in_steps = rain[during_run].sum(), steps.reindex(date_range).sum()
    if abs(in_steps - in_file) > 0.02 * in_file * (1 + 1e-9):  # Exactly 2% stays below it in spite of rounding.
        logger.warning(f"The station file has {in_file:.4g} of precipitation during the run, and the output has {in_steps:.4g}. "
                       f"Missing readings are filled in, and readings at irregular times can be skipped or counted twice.")

def _grid_origin(readings: pd.DatetimeIndex, date_range: pd.DatetimeIndex, step: pd.Timedelta) -> pd.Timestamp:
    """
    Midnight, or the first output time if more readings are on that grid (such as every hour at half past).
    The readings from one before the run to one after it decide, or else those of the whole file.
    """
    start, midnight = date_range[0], readings.min().normalize()

    def advantage(times):
        on_grid = [((times - origin) % step == pd.Timedelta(0)).sum() for origin in (start, midnight)]
        return on_grid[0] - on_grid[1]

    around_run = readings[(readings >= start - step) & (readings < date_range[-1] + date_range.freq + step)]
    return start if (advantage(around_run) or advantage(readings)) > 0 else midnight

def fill_in_missing_metdata(
        metdata: pd.DataFrame,
        met_key: Dict[str, str],
        date_range: pd.DatetimeIndex,
        metstation_freq: str,
        interp_method: str,
        wind_avg_method: str = "legacy_scalar",
        calm_threshold_mps: float = 0.2,
) -> pd.DataFrame:
    # keep only columns we intend to resample; coerce numeric
    metdata = metdata[met_key.values()]
    for col in metdata.columns:
        metdata.loc[:, col] = pd.to_numeric(metdata.loc[:, col], errors='coerce')

    # map raw column name -> parameter name (e.g., 'Precip' -> 'precipitation')
    col_to_param: dict[str, str] = {v: k for k, v in met_key.items()}

    # A row belongs to its time, like the sun's position and the NLDAS-2 values beside it. So it takes the readings
    # from half a step before its time up to half a step after it. See docs/What_Each_Row_Means.md.
    row_step = date_range[0] + date_range.freq - date_range[0]
    half = row_step / 2

    def for_each_row(readings, how):
        rows = readings.resample(date_range.freq, origin=date_range[0] - half, closed="right", label="left").aggregate(how)
        return rows.set_axis(rows.index + half)

    # interpolate at native cadence
    def at_every(step: pd.Timedelta) -> pd.DataFrame:
        times = metdata.resample(step, origin=_grid_origin(metdata.index, date_range, step)).asfreq().index
        # The file can end with readings at odd times. Rows after the last regular time use them as they are.
        end_of_row = date_range[0] + half - (date_range[0] + half - times[-1]) // row_step * row_step
        times = times.union(metdata.index[metdata.index > end_of_row])
        return metdata.reindex(metdata.index.union(times)).interpolate(method=interp_method).reindex(times)

    setting = date_range[0] + to_offset(metstation_freq) - date_range[0]
    usual = _usual_interval(metdata.index) or setting
    if usual != setting:
        logger.warning(f"The station file usually has a reading every {usual}, but metstation_freq is {metstation_freq}. "
                       f"Precipitation uses the time in the file, and everything else the shorter of the two.")
    met_native = at_every(min(usual, setting))

    # default aggregation: mean; precipitation -> sum
    aggregation_methods = {
        col: ("sum" if col_to_param.get(col) == "precipitation" else "mean")
        for col in met_native.columns
    }

    met_agg = for_each_row(met_native, aggregation_methods).reindex(date_range)
    rain = met_key.get("precipitation")
    if rain in metdata.columns:
        if usual > setting:
            # An amount counts once, so between slower readings it is not interpolated.
            met_agg[rain] = for_each_row(at_every(usual)[rain], "sum").reindex(date_range)
        _warn_if_rain_changed(metdata[rain], met_agg[rain], date_range, half)
    logger.trace(f"metdata after resample: {met_agg}")

    # optional: vector-mean wind override
    if wind_avg_method == "vector":
        spd_col = met_key.get("wind_speed")
        dir_col = met_key.get("wind_direction")
        if spd_col in met_native.columns and dir_col in met_native.columns:
            spd_native = met_native[spd_col].to_numpy(dtype=float)
            dir_native = met_native[dir_col].to_numpy(dtype=float)
            th_rad     = np.deg2rad(dir_native)

            u_native = -spd_native * np.sin(th_rad)
            v_native = -spd_native * np.cos(th_rad)  # <-- fix sign

            u_series = pd.Series(u_native, index=met_native.index)
            v_series = pd.Series(v_native, index=met_native.index)

            u_bar = for_each_row(u_series, "mean").reindex(date_range)
            v_bar = for_each_row(v_series, "mean").reindex(date_range)

            spd_vec = np.hypot(u_bar, v_bar)
            dir_vec = (np.degrees(np.arctan2(-u_bar, -v_bar)) % 360.0)
            dir_vec = dir_vec.where(spd_vec >= float(calm_threshold_mps), np.nan)

            met_agg.loc[:, spd_col] = spd_vec
            met_agg.loc[:, dir_col] = dir_vec
        else:
            logger.debug("Vector-mean requested but wind columns not present; using scalar means.")

    return met_agg

# Read Met Data
def read_metstation_data(metfile: str) -> Union[pd.DataFrame, None]:
    if not metfile:
        return None
    else:
        try:
            logger.info(f"Reading metstation data from {metfile}")
            utc = pytz.UTC
            metdata = pd.read_excel(metfile, skiprows=[1], index_col=0)
            metdata.tz_localize(utc)
            logger.trace(f"{metdata[:10]=}")
            logger.trace(f"{metdata[-10:]=}")
        except ValueError:
            logger.error(f"Could not read metstation data from {metfile}")
            raise
    return metdata
