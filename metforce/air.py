"""Hourly clear-air columns from the HRRR archives."""

from __future__ import annotations

import csv
import math
import re
import struct
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, local
from time import sleep

import numpy as np
import pandas as pd
import requests
import xarray as xr

from metforce.defaults import default_met_decimal

TILES = "https://hrrrzarr.s3.amazonaws.com"
GRIB = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com"
# Some ecCodes library builds share a native context without thread support.
GRIB_DECODE_LOCK = Lock()
LEVELS = (1013.2, *range(1000, 49, -25))
RADIUS_M = 6371229
GRID_PARALLEL, GRID_MERIDIAN = 38.5, -97.5  # HRRR's map, in degrees
GRAVITY = 9.80665
COLUMNS = ("height_m", "pressure_hpa", "temperature_k", "relative_humidity_percent")
NC_COLUMNS = (
    ("height", "altitude", "m"),
    ("air_pressure", "air_pressure", "Pa"),
    ("air_temperature", "air_temperature", "degC"),
    ("relative_humidity", "relative_humidity", "1"),
)
METRICS = {
    "table_water_kg_m2": "kg m-2",
    "hrrr_water_kg_m2": "kg m-2",
    "hrrr_cloud_percent": "%",
    "hrrr_downwelling_longwave_w_m2": "W m-2",
    "hrrr_temperature_c": "degC",
    "met_temperature_c": "degC",
}
GROUND = (("surface", "HGT"), ("surface", "PRES"), ("2m_above_ground", "TMP"))
WATER = ("entire_atmosphere_single_layer", "PWAT")
CLOUD = ("entire_atmosphere", "TCDC")
LONGWAVE = ("surface", "DLWRF")
WIND = (("10m_above_ground", "UGRD"), ("10m_above_ground", "VGRD"))
# GRIB2 discipline 0 parameter category and number.
GRIB_PARAMETERS = {
    "HGT": (3, 5),
    "PRES": (3, 0),
    "TMP": (0, 0),
    "SPFH": (1, 0),
    "DPT": (0, 6),
    "PWAT": (1, 3),
    "TCDC": (6, 1),
    "DLWRF": (5, 3),
    "UGRD": (2, 2),
    "VGRD": (2, 3),
}


class AirError(RuntimeError):
    """An air input, download or profile could not be used."""


class InvalidColumn(AirError):
    """An hour failed the air profile checks."""


class Unavailable(Exception):
    """A required archive object or value is absent."""


@dataclass(frozen=True)
class GridPoint:
    row: int
    col: int
    latitude: float
    longitude: float
    distance_m: float


def grid_north(longitude: float) -> float:
    """Direction of HRRR's grid north, in degrees clockwise from true north. HRRR gives its wind along the grid."""
    return math.sin(math.radians(GRID_PARALLEL)) * (longitude - GRID_MERIDIAN)


def grid_point(latitude: float, longitude: float) -> GridPoint:
    if not (-90 < latitude < 90 and -180 <= longitude <= 180):
        raise AirError("The site must be within the HRRR grid for the continental United States.")

    # Spherical Lambert conformal conic with both standard parallels at 38.5 N.
    parallel = math.radians(GRID_PARALLEL)
    cone = math.sin(parallel)
    factor = RADIUS_M * math.cos(parallel) * math.tan(math.pi / 4 + parallel / 2)**cone / cone

    def project(lat, lon):
        radius = factor / math.tan(math.pi / 4 + math.radians(lat) / 2)**cone
        angle = cone * math.radians(lon - GRID_MERIDIAN)
        return radius * math.sin(angle), -radius * math.cos(angle)

    x0, y0 = project(21.138123, -122.719528)
    x, y = project(latitude, longitude)
    i, j = (x - x0) / 3000, (y - y0) / 3000
    if not (-0.5 <= i < 1798.5 and -0.5 <= j < 1058.5):
        raise AirError("The site is outside the HRRR grid for the continental United States.")
    col, row = math.floor(i + 0.5), math.floor(j + 0.5)
    gx, gy = x0 + col * 3000, y0 + row * 3000
    lat = 2 * math.atan((factor / math.hypot(gx, gy))**(1 / cone)) - math.pi / 2
    lon = math.atan2(gx, -gy) / cone + math.radians(GRID_MERIDIAN)
    lat0, lon0 = map(math.radians, (latitude, longitude))
    hav = math.sin((lat - lat0) / 2)**2 + math.cos(lat) * math.cos(lat0) * math.sin((lon - lon0) / 2)**2
    return GridPoint(row, col, math.degrees(lat), math.degrees(lon), 2 * RADIUS_M * math.asin(math.sqrt(hav)))


def fetch(url: str, span: tuple[int, int | None] | None = None, *, session: requests.Session) -> bytes | None:
    """Fetch an object or one inclusive byte range. A 404 means it is absent."""
    headers = {"User-Agent": "weather-profile-client", "Accept-Encoding": "identity"}
    if span is not None:
        start, end = span
        headers["Range"] = f"bytes={start}-{'' if end is None else end}"
    with session.get(url, headers=headers, timeout=(10, 60), stream=True) as response:
        if response.status_code == 404:
            # Consuming a short S3 error response also returns its connection to the pool.
            _ = response.content
            return None
        response.raise_for_status()
        if span is None and response.status_code != 200:
            raise ValueError(f"the archive returned HTTP {response.status_code} for a whole object")
        if span is not None:
            content_range = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
            if response.status_code != 206 or not content_range:
                raise ValueError("the archive did not return a byte range")
            first, last, size = map(int, content_range.groups())
            start, end = span
            if first != start or last != (size - 1 if end is None else end):
                raise ValueError("the archive returned a different byte range")
        body = response.content
        if not body or (span is not None and len(body) != last - first + 1):
            raise ValueError("the archive returned an incomplete download")
        length = response.headers.get("Content-Length")
        if length is None and response.headers.get("Transfer-Encoding", "").lower() != "chunked":
            raise ValueError("the archive did not say how long the download is")
        if length not in (None, str(len(body))):
            raise ValueError("the archive returned an incomplete download")
        return body


def atomic_write(path, write, *, binary=False):
    """Publish a file only after its contents have been written and closed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = {"mode": "wb"} if binary else {"mode": "w", "encoding": "utf-8", "newline": ""}
    with TemporaryDirectory(dir=path.parent, prefix=f".{path.name}.") as staging:
        temporary = Path(staging) / path.name
        with temporary.open(**mode) as stream:
            write(stream)
        temporary.replace(path)


class Cache:
    def __init__(self, folder: Path):
        self.folder = folder
        self._sessions = []
        self._worker = local()
        self._lock = Lock()

    def session(self):
        if not hasattr(self._worker, "session"):
            session = requests.Session()
            session.trust_env = False  # Anonymous requests must not use netrc credentials.
            self._worker.session = session
            with self._lock:
                self._sessions.append(session)
        return self._worker.session

    def close(self):
        for session in self._sessions:
            session.close()

    def read(self, archive, key, decode, *, label, span=None):
        base, directory = (TILES, "tiles") if archive == "tiles" else (GRIB, "grib")
        filename = key if span is None else f"{key}@{span[0]}"
        path = self.folder / directory / filename
        with suppress(FileNotFoundError, ValueError):
            return decode(path.read_bytes())

        for attempt in range(3):
            try:
                data = fetch(f"{base}/{key}", span, session=self.session())
                if data is None:
                    raise Unavailable
                result = decode(data)
            except (requests.RequestException, OSError, ValueError) as error:
                if attempt == 2:
                    raise AirError(
                        f"HRRR download failed for {label}. {error}. "
                        "Run the command again to continue with the saved downloads."
                    ) from error
                sleep(0.5 * (attempt + 1))
            else:
                atomic_write(path, lambda stream: stream.write(data), binary=True)
                return result


def tile_codec():
    try:
        from numcodecs import Blosc
    except (ImportError, OSError) as error:
        raise AirError("Install numcodecs to read HRRR tiles.") from error
    return Blosc()


def tile_value(data, row, col):
    # Validate the Blosc header before passing a possibly cut-off chunk to the decoder.
    if len(data) < 16:
        raise ValueError("incomplete HRRR tile")
    unpacked, _, compressed = struct.unpack_from("<III", data, 4)
    if compressed != len(data):
        raise ValueError("incomplete HRRR tile")
    if unpacked not in (150 * 150 * 2, 150 * 150 * 4):
        raise ValueError(f"unsupported HRRR tile size of {unpacked} decoded bytes")
    codec = tile_codec()
    try:
        raw = codec.decode(data)
    except (RuntimeError, ValueError) as error:
        raise ValueError("invalid Blosc data in HRRR tile") from error
    if len(raw) != unpacked:
        raise ValueError("incorrect decoded length for HRRR tile")
    values = np.frombuffer(raw, f"<f{unpacked // (150 * 150)}").reshape(150, 150)
    return float(values[row, col])


def read_tile(cache, hour, point, level, field, *, product="prs"):
    key = f"{product}/{hour:%Y%m%d}/{hour:%Y%m%d_%H}z_anl.zarr/{level}/{field}/{level}/{field}"
    row, col = point.row, point.col
    return cache.read(
        "tiles", f"{key}/{row // 150}.{col // 150}",
        partial(tile_value, row=row % 150, col=col % 150), label=f"{utc(hour)} {level} {field}",
    )


def grib_index(raw, *, hour):
    """Map analysis fields in a NOAA inventory to inclusive byte ranges."""
    entries = []
    stamp = f"d={hour:%Y%m%d%H}"
    for line in raw.decode("ascii").splitlines():
        fields = line.split(":")
        if len(fields) < 6 or not fields[1].isdigit() or not fields[2].startswith("d="):
            raise ValueError("invalid HRRR GRIB inventory")
        if fields[2] != stamp:
            raise ValueError(f"HRRR GRIB inventory date and hour do not match {utc(hour)}")
        offset = int(fields[1])
        if entries and offset < entries[-1][0]:
            raise ValueError("HRRR GRIB inventory offsets are out of order")
        entries.append((offset, *fields[3:6]))
    if not entries or entries[0][0] != 0 or not raw.endswith(b"\n"):
        raise ValueError("incomplete HRRR GRIB inventory")
    starts = sorted({entry[0] for entry in entries})
    ends = dict(zip(starts, [start - 1 for start in starts[1:]] + [None]))
    return {
        (field, level): (start, ends[start])
        for start, field, level, product in entries if product.strip() == "anl"
    }


def check_grib_field(ec, message, level, field):
    category, number = GRIB_PARAMETERS[field]
    if (
        ec.codes_get_long(message, "discipline") != 0
        or ec.codes_get_long(message, "parameterCategory") != category
        or ec.codes_get_long(message, "parameterNumber") != number
    ):
        raise ValueError(f"HRRR GRIB message is not for {field}")
    surface = ec.codes_get_long(message, "typeOfFirstFixedSurface")
    if level == "surface":
        matches = surface == 1
    elif level in (WATER[0], CLOUD[0]):
        matches = surface in (10, 200) or (
            surface == 1 and ec.codes_get_long(message, "typeOfSecondFixedSurface") == 8
        )
    else:
        scale = ec.codes_get_long(message, "scaleFactorOfFirstFixedSurface")
        value = ec.codes_get_long(message, "scaledValueOfFirstFixedSurface") * 10.0**(-scale)
        if level.endswith("m_above_ground"):
            matches = surface == 103 and value == int(level.split("m_")[0])
        else:
            matches = surface == 100 and math.isclose(value, 100 * float(level[:-2]), abs_tol=0.1)
    if not matches:
        raise ValueError(f"HRRR GRIB message for {field} is not at {level}")
    if (level, field) in WIND and not ec.codes_get_long(message, "uvRelativeToGrid"):
        raise ValueError(f"HRRR GRIB message for {field} is not along the grid")


def grib_value(raw, *, ec, hour, point, level, field):
    if (
        len(raw) < 20 or raw[:4] != b"GRIB" or raw[7] != 2
        or int.from_bytes(raw[8:16], "big") != len(raw) or raw[-4:] != b"7777"
    ):
        raise ValueError("incomplete HRRR GRIB message")
    try:
        message = ec.codes_new_from_message(raw)
        try:
            expected = (int(hour.strftime("%Y%m%d")), hour.hour * 100)
            for date_key, time_key in (("dataDate", "dataTime"), ("validityDate", "validityTime")):
                if (ec.codes_get(message, date_key), ec.codes_get(message, time_key)) != expected:
                    raise ValueError(f"HRRR GRIB message date and hour do not match {utc(hour)}")
            check_grib_field(ec, message, level, field)
            nearest = ec.codes_grib_find_nearest(message, point.latitude, point.longitude % 360)[0]
            if nearest.distance > 0.1:
                raise ValueError("the HRRR GRIB grid does not match the selected grid point")
            if nearest.value == ec.codes_get(message, "missingValue") and ec.codes_get(message, "numberOfMissing"):
                return np.nan
            return float(nearest.value)
        finally:
            ec.codes_release(message)
    except ec.CodesInternalError as error:
        raise ValueError(f"invalid HRRR GRIB data for {field} at {level}: {error}") from error


def grib_reader(cache, hour, point):
    key = f"hrrr.{hour:%Y%m%d}/conus/hrrr.t{hour:%H}z.wrfprsf00.grib2"
    inventory = cache.read("full file", f"{key}.idx", partial(grib_index, hour=hour),
                           label=f"{utc(hour)} GRIB inventory")
    try:
        import eccodes as ec
    except (ImportError, RuntimeError, OSError) as error:
        raise AirError("Install the eccodes Python package and library to read HRRR GRIB files.") from error

    def read(level, field):
        if level in (WATER[0], CLOUD[0]):
            labels = ("entire atmosphere", "entire atmosphere (considered as a single layer)")
        elif level.endswith("m_above_ground"):
            labels = (level.replace("m_", " m ").replace("_", " "),)
        else:
            label = f"{level[:-2]} mb" if level.endswith("mb") else level
            labels = (label,)
        for label in labels:
            if (field, label) in inventory:
                span = inventory[field, label]
                def decode(raw):
                    with GRIB_DECODE_LOCK:
                        return grib_value(raw, ec=ec, hour=hour, point=point, level=level, field=field)

                return cache.read("full file", key, decode, label=f"{utc(hour)} {level} {field}", span=span)
        raise Unavailable

    return read


def saturation_pa(kelvin):
    celsius = kelvin - 273.15
    return 611.2 * np.exp(17.67 * celsius / (celsius + 243.5))


def relative_humidity(pressure_hpa, kelvin, specific_humidity):
    if not 0 <= specific_humidity < 1:
        return np.nan
    vapor = specific_humidity * pressure_hpa * 100 / (0.622 + 0.378 * specific_humidity)
    return min(100.0, 100 * vapor / saturation_pa(kelvin))


def read_batch(pool, get, keys):
    pending = {key: pool.submit(get, key) for key in keys}
    for future in as_completed(pending.values()):
        if future.exception() is not None:
            for queued in pending.values():
                queued.cancel()
            wait(pending.values())
            # A transfer failure in an already-running request takes precedence.
            errors = [item.exception() for item in pending.values() if not item.cancelled()]
            raise next((error for error in errors if error is not None and not isinstance(error, Unavailable)),
                       future.exception())
    return {key: future.result() for key, future in pending.items()}


def read_column(read, pool, hour):
    specific_humidity = ("2m_above_ground", "SPFH")

    def get(key):
        try:
            value = read(*key)
            if value == -10000 or not np.isfinite(value):
                raise Unavailable
            return value
        except Unavailable:
            if key in (specific_humidity, CLOUD, LONGWAVE):
                return np.nan
            raise

    surface = read_batch(pool, get, (*GROUND, specific_humidity, WATER, CLOUD, LONGWAVE))
    ground, pressure, temperature = (surface[key] for key in GROUND)
    pressure /= 100
    humidity = surface[specific_humidity]
    if np.isnan(humidity):
        dew_point = pool.submit(get, ("2m_above_ground", "DPT")).result()
        humidity = min(100.0, 100 * saturation_pa(dew_point) / saturation_pa(temperature))
    else:
        humidity = relative_humidity(pressure, temperature, humidity)

    levels = {p: f"{p:g}mb" for p in LEVELS if p < pressure}
    heights = read_batch(pool, get, ((level, "HGT") for level in levels.values()))
    above_ground = {p: level for p, level in levels.items() if heights[level, "HGT"] > ground + 20}
    first_level = max(above_ground, default=0)
    for p in levels:
        if p < first_level and p not in above_ground:
            raise InvalidColumn(f"HRRR {utc(hour)}: level {p:g} hPa dropped below the ground cutoff.")
    values = read_batch(pool, get, ((level, field) for level in above_ground.values() for field in ("TMP", "SPFH")))
    rows = [(ground, pressure, temperature, humidity)]
    for p, level in above_ground.items():
        kelvin = values[level, "TMP"]
        rows.append((heights[level, "HGT"], p, kelvin, relative_humidity(p, kelvin, values[level, "SPFH"])))
    profile = np.array([[round(z, 1) + 0.0, round(p, 2), round(t, 2), round(rh, 2) + 0.0]
                        for z, p, t, rh in rows])
    cloud, longwave = surface[CLOUD], surface[LONGWAVE]
    return profile, {
        "hrrr_water_kg_m2": surface[WATER],
        "hrrr_cloud_percent": cloud if 0 <= cloud <= 100 else np.nan,
        "hrrr_downwelling_longwave_w_m2": longwave if longwave > 0 else np.nan,
        "hrrr_temperature_c": temperature - 273.15,
    }


def utc(hour):
    return hour.strftime("%Y-%m-%dT%H:%M:%SZ")


def validate(hour, rows, hrrr_water):
    """Check the actual CSV values, including their rounding."""
    def refuse(row, problem):
        raise InvalidColumn(f"HRRR {utc(hour)}, row {row + 1}: {problem}")

    if len(rows) < 2:
        refuse(len(rows), "missing pressure levels through 50 hPa.")
    if len(rows) > 400:
        refuse(0, "a table can have at most 400 rows of air.")
    height, hpa, kelvin, humidity = rows.T
    bad = np.flatnonzero((np.diff(height) < 1) | (np.diff(hpa) >= 0))
    if bad.size:
        refuse(bad[0] + 1, "heights must rise by at least 1 m and pressures must fall.")
    first = next((i for i in range(1, len(hpa)) if np.isfinite(hpa[i])), None)
    if first is None:
        refuse(1, "missing pressure levels through 50 hPa.")
    if hpa[first] not in LEVELS:
        refuse(first, f"unexpected pressure level {hpa[first]:g} hPa.")
    start = LEVELS.index(hpa[first]) - first + 1
    if start < 0:
        refuse(1, "missing pressure level above the available HRRR levels.")
    for row, (actual, expected_level) in enumerate(zip_longest(hpa[1:], LEVELS[start:]), 1):
        if expected_level is None:
            refuse(row, f"unexpected pressure level {actual:g} hPa after 50 hPa.")
        if actual != expected_level:
            refuse(row, f"missing pressure level {expected_level:g} hPa.")
    bounds = ((0, 80000), (0.001, 1100), (150, 340), (0, 100))
    for name, values, (low, high) in zip(COLUMNS, rows.T, bounds):
        bad = np.flatnonzero(~((low <= values) & (values <= high)))
        if bad.size:
            refuse(bad[0], f"{name} must be between {low:g} and {high:g}.")
    # Standard-atmosphere pressure in the troposphere, where HRRR ground lies.
    base_pressure = 1013.25 * max(0, 1 - 0.0065 * height[0] / 288.15)**5.25588
    if height[0] > 11000 or abs(hpa[0] - base_pressure) > 0.15 * base_pressure:
        refuse(0, f"ground pressure {hpa[0]:g} hPa is outside the expected range at {height[0]:g} m.")
    if 0 < humidity.max() <= 1:
        refuse(humidity.argmax(), "relative humidity must be in percent and the reader requires a value above 1% for moist air.")

    vapor_share = saturation_pa(kelvin) * humidity / hpa / 10000
    bad = np.flatnonzero(vapor_share > 0.1)
    if bad.size:
        refuse(bad[0], "more than a tenth of the air would be water vapor.")
    scale = 287.05 * kelvin / (1 - 0.378 * vapor_share) / GRAVITY
    expected = (scale[1:] + scale[:-1]) / 2 * np.log(hpa[:-1] / hpa[1:])
    error = np.diff(height) - expected
    # 40 hours at ten sites in December 2026 showed up to 20 m beyond the 2% layer allowance.
    bad = np.flatnonzero((abs(error) > 30 + 0.02 * expected) |
                         (abs(np.cumsum(error)) > 50 + 0.05 * np.cumsum(expected)))
    if bad.size:
        row = bad[0]
        refuse(row + 1, f"layer thickness is {height[row + 1] - height[row]:.1f} m. Pressure and temperature give {expected[row]:.1f} m.")

    q = 0.622 * vapor_share / (1 - 0.378 * vapor_share)
    water = float(np.sum((q[1:] + q[:-1]) / 2 * -np.diff(hpa) * 100 / GRAVITY))
    if not np.isfinite(hrrr_water) or hrrr_water < 0:
        refuse(len(rows) - 1, "HRRR total water must be finite and nonnegative.")
    # 40 hours at ten sites in December 2026 showed differences up to 0.10 kg/m2 in dry air.
    water_limit = max(0.15, 0.02 * hrrr_water)
    if abs(water - hrrr_water) > water_limit:
        refuse(len(rows) - 1, f"column water is {water:.3f} kg/m2 and HRRR gives {hrrr_water:.3f} kg/m2. "
               f"The limit is {water_limit:.3f} kg/m2.")
    return water


@dataclass
class Hour:
    time: pd.Timestamp
    archive: str
    rows: np.ndarray
    metrics: dict[str, float]

    @property
    def filename(self):
        return f"{self.time:%Y%m%dT%H%M%SZ}.csv"


def write_table(folder, hour):
    def write(stream):
        stream.write(f"# valid_time = {utc(hour.time)}\n")
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(COLUMNS)
        writer.writerows((f"{z:.1f}", f"{p:.2f}", f"{t:.2f}", f"{rh:.2f}") for z, p, t, rh in hour.rows)

    atomic_write(folder / hour.filename, write)


def write_index(folder, hours):
    def write(stream):
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("valid_time", "file", "archive", *METRICS))
        for hour in hours:
            values = (hour.metrics[name] for name in METRICS)
            numbers = (format(value, ".12g") if np.isfinite(value) else "" for value in values)
            writer.writerow((utc(hour.time), hour.filename, hour.archive, *numbers))

    atomic_write(folder / "hours.csv", write)


def write_group(path, hours, point):
    levels = max((len(hour.rows) for hour in hours), default=0)
    data = np.full((len(hours), levels, 4), np.nan)
    for i, hour in enumerate(hours):
        data[i, :len(hour.rows)] = hour.rows
    data[:, :, 1] *= 100
    data[:, :, 2] -= 273.15
    data[:, :, 3] /= 100
    ds = xr.Dataset(coords={
        "time": ("time", np.array([hour.time.to_datetime64() for hour in hours], dtype="datetime64[ns]"),
                 {"standard_name": "time"}),
        "level": ("level", np.arange(levels, dtype="int32"), {"long_name": "table row index, 0 is ground"}),
    }, attrs={
        "source": "NOAA High-Resolution Rapid Refresh (HRRR)",
        "grid_row": point.row, "grid_column": point.col, "grid_latitude": point.latitude,
        "grid_longitude": point.longitude, "grid_distance_m": point.distance_m,
        "archive": f"tiles: {TILES}; full file: {GRIB}",
        "humidity_reference": "liquid water at all temperatures (Bolton 1980)",
        "comment": "clear air only, HRRR's clouds are not included",
    })
    for i, (name, standard_name, units) in enumerate(NC_COLUMNS):
        ds[name] = (("time", "level"), data[:, :, i], {"standard_name": standard_name, "units": units})
    for name, units in METRICS.items():
        ds[name] = ("time", np.array([hour.metrics[name] for hour in hours], dtype=float), {"units": units})
    ds["archive"] = ("time", np.array([hour.archive for hour in hours], dtype=str))
    ds["file"] = ("time", np.array([hour.filename for hour in hours], dtype=str))
    ds.to_netcdf(path, engine="netcdf4", mode="a", group="air")


def output_folder(folder, name="Air folder"):
    folder = Path(folder).resolve()
    for part in (folder, *folder.parents):
        if part.exists() and not part.is_dir():
            raise AirError(f"{name} is {'' if part == folder else 'under '}a file: {part}. Choose another directory.")
    return folder


def hrrr_cache_folder(tmp_data_folder):
    """HRRR downloads are kept beside the temporary weather folder."""
    temporary = Path(tmp_data_folder).expanduser().resolve()
    if temporary == temporary.parent:
        raise AirError("Choose a tmp_grib_folder below the filesystem root so HRRR can use a sibling folder.")
    return output_folder(temporary.with_name(f"{temporary.name}-hrrr"), "Folder for HRRR downloads")


def prepare_air(required, outfile, air, weather_paths):
    point = grid_point(required.latitude, required.longitude)
    folder = output_folder(air.folder or outfile.with_name(f"{outfile.stem}-air"))
    for path in weather_paths:
        if path is not None and path.resolve() in (folder, *folder.parents):
            raise AirError(f"Air folder conflicts with weather output {path}. Choose a directory for the air tables.")
    tile_codec()
    return point, folder


def read_air_group(path):
    try:
        ds = xr.open_dataset(path, engine="netcdf4", group="air")
    except (OSError, ValueError) as error:
        problem = "The file has no air group." if "group not found" in str(error) else error
        raise AirError(f"Cannot read hourly air from {path}. {problem}") from error
    with ds:
        required = ("time", "level", "file", "archive", *(name for name, _, _ in NC_COLUMNS), *METRICS)
        missing = [name for name in required if name not in ds.variables]
        if missing:
            raise AirError(f"Missing variables in the NetCDF air group: {', '.join(missing)}.")
        data = np.stack([ds[name].values for name, _, _ in NC_COLUMNS], axis=-1)
        data[:, :, 1] /= 100
        data[:, :, 2] += 273.15
        data[:, :, 3] *= 100
        hours = []
        for i, time in enumerate(ds.time.values):
            present = np.flatnonzero(~np.isnan(data[i]).all(axis=1))
            end = present[-1] + 1 if present.size else 0
            rows = np.round(data[i, :end], 2) + 0.0
            metrics = {name: float(ds[name].values[i]) for name in METRICS}
            hour = Hour(pd.Timestamp(time), str(ds.archive.values[i]), rows, metrics)
            validate(hour.time, rows, metrics["hrrr_water_kg_m2"])
            hours.append(hour)
        return hours


def read_hour(cache, hour, point, tile_pool, grib_pool):
    try:
        return "tiles", read_column(partial(read_tile, cache, hour, point), tile_pool, hour)
    except Unavailable:
        print(f"HRRR {utc(hour)} needs the full file, about 100 MB by byte range.", flush=True)
        reader = grib_pool.submit(grib_reader, cache, hour, point).result()
        return "full file", read_column(reader, grib_pool, hour)


def write_hourly_air(required, cache_folder, point, folder, met_df, nc_path=None):
    """Fetch after weather output. Keep completed hours even if a later hour fails."""
    start = pd.Timestamp(required.start_range).floor("h")
    end = pd.Timestamp(required.end_range).ceil("h")
    times = pd.date_range(start, end, freq="h")
    cache = Cache(cache_folder)
    print(f"HRRR air: {len(times)} hours, about 2 MB per hour from tiles "
          f"({2 * len(times)} MB before cache reuse).", flush=True)

    names = {f"{hour:%Y%m%dT%H%M%SZ}.csv" for hour in times}
    old = sorted(path.name for path in folder.glob("????????T??????Z.csv") if path.name not in names)
    if old:
        print(f"Air tables outside this run: {', '.join(old)}")

    temperatures = met_df.get("temperature", pd.Series(dtype=float))
    if isinstance(temperatures.index, pd.DatetimeIndex) and temperatures.index.tz is not None:
        temperatures = temperatures.tz_convert("UTC").tz_localize(None)
    hours, missing, rejected = [], [], []
    try:
        with ThreadPoolExecutor(max_workers=12) as tile_pool, ThreadPoolExecutor(max_workers=4) as grib_pool:
            for finished, hour in enumerate(times, 1):
                try:
                    archive, (rows, diagnostics) = read_hour(cache, hour, point, tile_pool, grib_pool)
                    water = validate(hour, rows, diagnostics["hrrr_water_kg_m2"])
                except Unavailable:
                    missing.append(utc(hour))
                except InvalidColumn as error:
                    rejected.append(str(error))
                else:
                    met_temp = temperatures.get(hour, np.nan)
                    met_temp = float(f"{met_temp:.{default_met_decimal['temperature']}f}")
                    diagnostics.update(table_water_kg_m2=water, met_temperature_c=met_temp)
                    record = Hour(hour, archive, rows, diagnostics)
                    write_table(folder, record)
                    hours.append(record)

                if len(times) > 24 and finished % 24 == 0:
                    print(f"HRRR air: {finished} of {len(times)} hours finished.", flush=True)
    finally:
        cache.close()
        problems = [f"Missing HRRR hours: {', '.join(missing)}"] if missing else []
        problems.extend(rejected)
        if hours:
            write_index(folder, hours)
            if nc_path is not None:
                write_group(nc_path, hours, point)
            summarize(folder, hours)
            for problem in problems:
                print(problem)

    if problems:
        if not hours:
            raise AirError("\n".join(problems))
        raise AirError(f"HRRR air is incomplete. {len(missing)} missing and {len(rejected)} rejected hours.")


def summarize(folder, hours):
    water, temperature, cloud_cover = [], [], []
    for hour in hours:
        values = hour.metrics
        if (total := values["hrrr_water_kg_m2"]):
            water.append(100 * abs(values["table_water_kg_m2"] / total - 1))
        cloud_cover.append(values["hrrr_cloud_percent"])
        if np.isfinite(values["met_temperature_c"]):
            temperature.append(abs(values["hrrr_temperature_c"] - values["met_temperature_c"]))
    water_text = f"{max(water):.2f}%" if water else "unknown"
    temp_text = f"{max(temperature):.2f} C" if temperature else "unknown"
    print(f"HRRR air: {len(hours)} hours written | largest water difference {water_text} | "
          f"{sum(c > 5 for c in cloud_cover)} hours above 5% cloud ({sum(np.isnan(cloud_cover))} unknown) | "
          f"largest 2 m temperature difference {temp_text} | {folder}", flush=True)
