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
OTHER_SOURCE = f'Name another source under [parameters.{PARAMETER}], such as "nldas2" or "brunt".'


def _longwave(cache: air.Cache, point: air.GridPoint, hour: pd.Timestamp) -> float:
    """HRRR's own value at one whole hour, or NaN if neither archive has it."""
    def tile(level, field):  # HRRR's surface files, which have more hours than the pressure files
        return air.read_tile(cache, hour, point, level, field, product="sfc")

    def full_file(level, field):  # the pressure file, the only one with a few hours of 2016
        return air.grib_reader(cache, hour, point)(level, field)

    for read in (tile, full_file):
        try:
            value = read(*air.LONGWAVE)
        except air.Unavailable:
            continue
        if 0 < value < 1000:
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
    logger.info(f"Reading HRRR longwave for {len(hours)} hours, {point.distance_m / 1000:.1f} km from the site")
    try:
        with ThreadPoolExecutor(max_workers=12) as pool:
            values = pd.Series(list(pool.map(partial(_longwave, cache, point), hours)), index=hours, dtype=float)
    except OSError as error:
        raise air.AirError(f"Cannot keep HRRR downloads in {cache_folder}. {error}") from error
    finally:
        cache.close()
    missing = [air.utc(hour) for hour in hours[values.isna()]]
    if missing:
        more = f" and {len(missing) - 10} more" if len(missing) > 10 else ""
        raise air.AirError(f"HRRR has no longwave for {len(missing)} of {len(hours)} hours: "
                           f"{', '.join(missing[:10])}{more}. {OTHER_SOURCE}")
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
    hours = date_range.floor("h").append(date_range.ceil("h")).unique().sort_values()
    values = hourly_longwave(hours, latitude, longitude, air.hrrr_cache_folder(tmp_data_folder))
    logger.info(f"HRRR longwave is {values.min():.0f} to {values.max():.0f} W/m2")
    rows = values.reindex(hours.union(date_range)).interpolate("time").reindex(date_range)
    return pd.DataFrame({PARAMETER: rows})
