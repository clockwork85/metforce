from enum import Enum
import datetime
from typing import Dict, List

import eccodes
import numpy as np
import pandas as pd

from metforce.logger_config import logger

class GID(Enum):
    TMP_2M_ABOVE_GROUND_TEMPERATURE = 0
    ABOVE_GROUND_SPECIFIC_HUMIDITY = 1
    SURFACE_PRESSURE = 2
    ABOVE_GROUND_ZONAL_WIND_SPEED = 3
    ABOVE_GROUND_MERIDIONAL_WIND_SPEED = 4
    LW_RADIATION_FLUX_DOWNWARDS = 5
    FRACTION_OF_TOTAL_PRECIPITATION_CONV = 6
    POTENTIAL_ENERGY = 7
    POTENTIAL_EVAPORATION = 8
    PRECIPITATION_HOURLY_TOTAL = 9
    SW_RADIATION_FLUX_DOWNWARDS = 10

def get_pressure_grib(gid_list: List, latitude: float, longitude: float) -> float:
    # logger.trace(f"{gid_list=}")
    # logger.trace(f"{GID.SURFACE_PRESSURE=}")
    # logger.trace(f"{GID.SURFACE_PRESSURE.value=}")
    gid = gid_list[GID.SURFACE_PRESSURE.value]
    nearest = eccodes.codes_grib_find_nearest(gid, latitude, longitude)[0]
    pressure_in_Pa = nearest.value
    # The met file's Press column is mbar (hPa); 1 mbar = 100 Pa.
    pressure_in_mbar = pressure_in_Pa / 100.0
    return pressure_in_mbar


def get_temperature_grib(gid_list: List, latitude: float, longitude: float) -> float:
    gid = gid_list[GID.TMP_2M_ABOVE_GROUND_TEMPERATURE.value]
    nearest = eccodes.codes_grib_find_nearest(gid, latitude, longitude)[0]
    temperature_in_K = nearest.value
    temperature_in_C = temperature_in_K - 273.15
    return temperature_in_C


def get_relative_humidity_grib(
    gid_list: List, latitude: float, longitude: float
) -> float:
    gid = gid_list[GID.ABOVE_GROUND_SPECIFIC_HUMIDITY.value]
    temperature_celsius = get_temperature_grib(gid_list, latitude, longitude)
    pressure_Pa = get_pressure_grib(gid_list, latitude, longitude) * 100.0  # mbar -> Pa
    nearest = eccodes.codes_grib_find_nearest(gid, latitude, longitude)[0]
    specific_humidity = nearest.value
    # Saturation vapour pressure in hPa
    es = 6.112 * np.exp(17.67 * temperature_celsius / (temperature_celsius + 243.5))
    es = es * 100.0 # Convert to Pa
    # Vapor pressure in hPa
    e = specific_humidity * pressure_Pa / (0.622 + (0.378 * specific_humidity))
    relative_humidity = e / es
    return relative_humidity * 100.0

def get_zonal_wind_speed_grib(gid_list: List, latitude: float, longitude: float) -> float:
    gid = gid_list[GID.ABOVE_GROUND_ZONAL_WIND_SPEED.value]
    nearest = eccodes.codes_grib_find_nearest(gid, latitude, longitude)[0]
    zonal_wind_speed = nearest.value
    return zonal_wind_speed

def get_meridional_wind_speed_grib(gid_list: List, latitude: float, longitude: float) -> float:
    gid = gid_list[GID.ABOVE_GROUND_MERIDIONAL_WIND_SPEED.value]
    nearest = eccodes.codes_grib_find_nearest(gid, latitude, longitude)[0]
    meridional_wind_speed = nearest.value
    return meridional_wind_speed
def get_wind_speed_grib(gid_list: List, latitude: float, longitude: float, surface_roughness: float=0.34) -> float:
    zonal_wind_speed = get_zonal_wind_speed_grib(gid_list, latitude, longitude)
    meridional_wind_speed = get_meridional_wind_speed_grib(gid_list, latitude, longitude)

    wind_speed_10m = np.sqrt(zonal_wind_speed**2 + meridional_wind_speed**2)
    wind_speed_2m = wind_speed_10m * np.log(2/surface_roughness) / np.log(10/surface_roughness)

    return wind_speed_2m

def get_wind_direction(gid_list: List, latitude: float, longitude: float) -> float:
    zonal_wind_speed = get_zonal_wind_speed_grib(gid_list, latitude, longitude)
    meridional_wind_speed = get_meridional_wind_speed_grib(gid_list, latitude, longitude)

    if zonal_wind_speed == 0 and meridional_wind_speed == 0:
        return 0
    elif zonal_wind_speed != 0:
        wind_direction = np.degrees(np.arctan2(zonal_wind_speed, meridional_wind_speed))
    else:
        wind_direction = np.degrees(np.pi/2.0*(meridional_wind_speed/np.abs(meridional_wind_speed)))

    if wind_direction < 0:
        wind_direction = wind_direction + 360.0

    return wind_direction

def get_shortwave_radiation(gid_list: List, latitude: float, longitude: float) -> float:
    gid = gid_list[GID.SW_RADIATION_FLUX_DOWNWARDS.value]
    nearest = eccodes.codes_grib_find_nearest(gid, latitude, longitude)[0]
    shortwave_radiation = nearest.value
    if shortwave_radiation < 0:
        shortwave_radiation = 0.0
    return shortwave_radiation

def get_longwave_radiation(gid_list: List, latitude: float, longitude: float) -> float:
    gid = gid_list[GID.LW_RADIATION_FLUX_DOWNWARDS.value]
    nearest = eccodes.codes_grib_find_nearest(gid, latitude, longitude)[0]
    longwave_radiation = nearest.value
    return longwave_radiation

def get_precipitation(gid_list: List, latitude: float, longitude: float) -> float:
    gid = gid_list[GID.PRECIPITATION_HOURLY_TOTAL.value]
    nearest = eccodes.codes_grib_find_nearest(gid, latitude, longitude)[0]
    precipitation = nearest.value
    return precipitation


grib_function_mapper = {
    "pressure": get_pressure_grib,
    "temperature": get_temperature_grib,
    "relative_humidity": get_relative_humidity_grib,
    "precipitation": get_precipitation,
    "wind_speed": get_wind_speed_grib,
    "wind_direction": get_wind_direction,
    "global_shortwave": get_shortwave_radiation,
    "downwelling_lwir": get_longwave_radiation,
}



def retrieve_gid_list(gribfile: str) -> List:
    # with statement guarantees that an fid.close() is performed
    logger.trace(f"Opening file: {gribfile}")
    with open(gribfile, "rb") as fid:

        # Get number of data layers from GRIB file (known as messages)
        try:
            message_count = eccodes.codes_count_in_file(fid)
        except Exception as e:
            logger.error(f"Error in {gribfile} - {e}")
            raise e
        # Get a pointer list to each data layer
        gid_list = [eccodes.codes_grib_new_from_file(fid) for i in range(message_count)]
        if len(gid_list) == 0: 
            # gid list is empty when there was an issue downloading the file.
            logger.warning(f"gid_list for {gribfile} is empty. Possible solution is to delete and redownload file.")

    return gid_list


def build_grib_df(
    parameters: List[str],
    grib_dates_and_files: Dict[datetime.datetime, str],
    latitude: float,
    longitude: float,
) -> pd.DataFrame:
    """
    Builds a dataframe of grib data for a given list of parameters and dates
    """
    logger.debug("Building grib dataframe")
    logger.trace(f"{len(grib_dates_and_files)=}")
    try:
        grib_dates = sorted(grib_dates_and_files.keys())
        # logger.trace(f"{len(grib_dates)=}")
        # logger.trace(f"{grib_dates[:5]=}")
        # logger.trace(f"{grib_dates[-5:]=}")
        # parameter_series_dict = {
        #     parameter: pd.Series(
        #         [
        #             grib_function_mapper[parameter](
        #                 retrieve_gid_list(grib_dates_and_files[date]),
        #                 latitude,
        #                 longitude,
        #             )
        #             for date in grib_dates
        #         ],
        #         index=grib_dates,
        #     )
        #     for parameter in parameters
        #     if parameter in grib_function_mapper
        # }
        parameter_data_dict = {parameter: [] for parameter in parameters}

        for date in grib_dates:
            gid_list = retrieve_gid_list(grib_dates_and_files[date])
            for parameter in parameters: 
                if parameter in grib_function_mapper:
                    parameter_data_dict[parameter].append(grib_function_mapper[parameter](gid_list, latitude, longitude))
                else: 
                    raise NotImplementedError(f"Parameter {parameter} not in grib function mapper {grib_function_mapper}")
        logger.trace(f"{parameter_data_dict=}")
        parameter_series_dict = { 
            parameter: pd.Series(data, index=grib_dates) for parameter, data in parameter_data_dict.items()
        }
        logger.trace(f"{parameter_series_dict=}")
        
        if len(parameter_series_dict) != len(parameters):
            missing_parameters = set(parameters) - set(parameter_series_dict.keys())
            raise KeyError(
                f"The following parameters are not available in GRIB LDAS data: {missing_parameters}"
            )
        grib_df = pd.DataFrame(parameter_series_dict)
        logger.debug(f"Grib dataframe built.")
        logger.trace(f"{grib_df[:10]}")
        return grib_df
    except Exception as e:
        logger.error(f"Error building grib dataframe: {e}")
        raise e
