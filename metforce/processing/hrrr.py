"""Wind, and longwave from the sky with its clouds, from the HRRR weather model."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import partial

import numpy as np
import pandas as pd

from metforce import air
from metforce.data_types import Parameters
from metforce.logger_config import logger
from metforce.physics.wind import DEFAULT_ROUGHNESS, speed_at_2m, wind_from_direction

FIRST_HOUR = pd.Timestamp("2016-08-23 14:00")  # older HRRR files have no longwave, and are not used for wind either
LONGWAVE = "downwelling_lwir"
# What is read for each parameter.
FIELDS = {LONGWAVE: (air.LONGWAVE,), "wind_speed": air.WIND, "wind_direction": air.WIND}


def _possible(field, value: float) -> bool:
    return 0 < value < 1000 if field == air.LONGWAVE else abs(value) < 100


def _value(cache: air.Cache, point: air.GridPoint, field, hour: pd.Timestamp) -> float:
    """HRRR's own value at one whole hour, or NaN if neither archive has it."""
    def tile():  # HRRR's surface files, which have more hours than the pressure files
        return air.read_tile(cache, hour, point, *field, product="sfc")

    def full_file():  # the pressure file, the only one with a few hours of 2016
        return air.grib_reader(cache, hour, point)(*field)

    for read in (tile, full_file):
        try:
            value = read()
        except air.Unavailable:
            continue
        if _possible(field, value):
            return value
    return np.nan


def hourly_values(names: list[str], hours: pd.DatetimeIndex, latitude: float, longitude: float, cache_folder) -> pd.DataFrame:
    """The fields of these parameters at whole UTC hours and the nearest grid point. An hour is never filled in."""
    def other(names):
        return f'Name another source under {" and ".join(f"[parameters.{name}]" for name in names)}, such as "nldas2".'

    groups = {}
    for name in names:
        groups.setdefault("longwave" if name == LONGWAVE else "wind", []).append(name)
    what = " and ".join(groups)
    try:
        point = air.grid_point(latitude, longitude)
    except air.AirError as error:
        raise air.AirError(f"{error} {other(names)}") from None
    if hours[0] < FIRST_HOUR:
        raise air.AirError(f"metforce has HRRR {what} from {air.utc(FIRST_HOUR)} on, and this run starts before it. {other(names)}")
    air.tile_codec()
    cache = air.Cache(cache_folder)
    logger.info(f"Reading HRRR {what} for {len(hours)} hours, {point.distance_m / 1000:.1f} km from the site")
    fields = list(dict.fromkeys(field for name in names for field in FIELDS[name]))
    try:
        with ThreadPoolExecutor(max_workers=12) as pool:
            values = pd.DataFrame({field[1]: list(pool.map(partial(_value, cache, point, field), hours)) for field in fields},
                                  index=hours, dtype=float)
    except OSError as error:
        raise air.AirError(f"Cannot keep HRRR downloads in {cache_folder}. {error}") from error
    finally:
        cache.close()
    for group, members in groups.items():
        read = values[[field[1] for field in FIELDS[members[0]]]]
        missing = [air.utc(hour) for hour in hours[read.isna().any(axis=1)]]
        if missing:
            more = f" and {len(missing) - 10} more" if len(missing) > 10 else ""
            raise air.AirError(f"HRRR has no {group} for {len(missing)} of {len(hours)} hours: "
                               f"{', '.join(missing[:10])}{more}. {other(members)}")
    if "UGRD" in values:
        # HRRR's wind follows its grid, which is turned against true north.
        turn, along_x, along_y = np.radians(air.grid_north(point.longitude)), values["UGRD"], values["VGRD"]
        values["east"] = along_x * np.cos(turn) + along_y * np.sin(turn)
        values["north"] = along_y * np.cos(turn) - along_x * np.sin(turn)
        values["speed"] = np.hypot(along_x, along_y)
    return values


def process_hrrr_data(
    parameters: Parameters,
    date_range: pd.DatetimeIndex,
    latitude: float,
    longitude: float,
    tmp_data_folder: str,
    wind_roughness: float = DEFAULT_ROUGHNESS,
) -> pd.DataFrame | None:
    """Give longwave and wind at each weather row, on a straight line between whole hours."""
    names = [name for name in FIELDS if parameters.get(name, {}).get("source") == "hrrr"]
    if not names:
        return None
    hours = date_range.floor("h").append(date_range.ceil("h")).unique().sort_values()
    values = hourly_values(names, hours, latitude, longitude, air.hrrr_cache_folder(tmp_data_folder))
    rows = values.reindex(hours.union(date_range)).interpolate("time").reindex(date_range)
    result = pd.DataFrame(index=date_range)
    if LONGWAVE in names:
        logger.info(f"HRRR longwave is {values['DLWRF'].min():.0f} to {values['DLWRF'].max():.0f} W/m2")
        result[LONGWAVE] = rows["DLWRF"]
    if "wind_speed" in names:
        result["wind_speed"] = speed_at_2m(rows["speed"], wind_roughness)
        logger.info(f"HRRR wind at 2 m is {result['wind_speed'].min():.1f} to {result['wind_speed'].max():.1f} m/s, "
                    f"with a roughness length of {wind_roughness:g} m")
    if "wind_direction" in names:
        # Between hours, the direction of the vector on the line between them.
        result["wind_direction"] = [wind_from_direction(*vector) for vector in zip(rows["east"], rows["north"])]
    return result
