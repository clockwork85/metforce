"""Longwave from the sky as the HRRR weather model gives it, clouds included."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import numpy as np
import pandas as pd

from metforce import air
from metforce.data_types import Parameters
from metforce.logger_config import logger

PARAMETER = "downwelling_lwir"
FIRST_HOUR = pd.Timestamp("2016-08-23 14:00")  # older HRRR files have no longwave
OTHER_SOURCE = f'Set source = "nldas2" under [parameters.{PARAMETER}] to use NLDAS-2 instead.'


def _longwave(cache: air.Cache, point: air.GridPoint, hour: pd.Timestamp) -> float:
    """HRRR's own value at one whole hour, or NaN if neither archive has it."""
    def tiles(level, field):
        return air.read_tile(cache, hour, point, level, field)

    def full_file(level, field):
        return air.grib_reader(cache, hour, point)(level, field)

    for read in (tiles, full_file):
        try:
            value = read(*air.LONGWAVE)
        except air.Unavailable:
            continue
        if np.isfinite(value) and value > 0:
            return value
    return np.nan


def hourly_longwave(hours: pd.DatetimeIndex, latitude: float, longitude: float, cache_folder) -> pd.Series:
    """Read whole UTC hours at the nearest grid point. An hour is never filled in."""
    try:
        point = air.grid_point(latitude, longitude)
    except air.AirError as error:
        raise air.AirError(f"{error} {OTHER_SOURCE}") from None
    if hours[0] < FIRST_HOUR:
        raise air.AirError(f"HRRR longwave starts at {air.utc(FIRST_HOUR)}, and this run starts before it. {OTHER_SOURCE}")
    air.tile_codec()
    cache = air.Cache(cache_folder)
    print(f"HRRR longwave: {len(hours)} hours, {point.distance_m / 1000:.1f} km from the site.", flush=True)
    try:
        with ThreadPoolExecutor(max_workers=12) as pool:
            values = pd.Series(list(pool.map(partial(_longwave, cache, point), hours)), index=hours, dtype=float)
    finally:
        cache.close()
    missing = [air.utc(hour) for hour in hours[values.isna()]]
    if missing:
        raise air.AirError(f"HRRR has no longwave for {len(missing)} of {len(hours)} hours: "
                           f"{', '.join(missing)}. {OTHER_SOURCE}")
    return values


def process_hrrr_data(
    parameters: Parameters,
    date_range: pd.DatetimeIndex,
    latitude: float,
    longitude: float,
    tmp_data_folder: str,
) -> pd.DataFrame | None:
    """Give the longwave at each weather row, on a straight line between whole hours."""
    if parameters.get(PARAMETER, {}).get("source") != "hrrr":
        return None
    hours = pd.date_range(date_range[0].floor("h"), date_range[-1].ceil("h"), freq="h")
    values = hourly_longwave(hours, latitude, longitude, air.cache_folder(tmp_data_folder))
    logger.info(f"HRRR longwave from {values.min():.0f} to {values.max():.0f} W/m2 over {len(hours)} hours")
    rows = values.reindex(hours.union(date_range)).interpolate("time").reindex(date_range)
    return pd.DataFrame({PARAMETER: rows})
