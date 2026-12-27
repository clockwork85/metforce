from datetime import datetime
from typing import Any, Optional, Dict

from pydantic import BaseModel, Field, field_validator, model_validator
import toml

from metforce.data_types import Parameters, ParameterConfig
from metforce.defaults import (
    default_global_fraction,
    default_global_coszenith,
    default_met,
    default_met_keys,
    default_met_sources,
    default_model_sources,
    default_met_grib,
    default_optional_met,
    hrrr_parameters,
)
from metforce.logger_config import logger
from metforce.physics.wind import DEFAULT_ROUGHNESS, roughness_length

class OutputConfig(BaseModel):
    """Output selection and NetCDF metadata"""

    format: str = Field("both", description="'met' | 'netcdf' | 'both'")
    title: str | None = None
    institution: str | None = None
    references: str | None = None

    instrument_library: str | None = Field(None, description="Path to custom instrument library TOML file (optional)")
    comment: str | None = Field(None, description="Global dataset comment (optional")

    @field_validator("format")
    @classmethod
    def _check_format(cls, v: str) -> str:
        allowed = {"met", "netcdf", "both"}
        if v not in allowed:
            raise ValueError(f"Invalid format: {v}")
        return v

class AirConfig(BaseModel):
    source: str
    folder: str | None = None

    @model_validator(mode="before")
    @classmethod
    def check_settings(cls, values):
        if not isinstance(values, dict):
            raise ValueError("[air] must be a table with source and optional folder.")
        unknown = sorted(values.keys() - {"source", "folder"})
        if unknown:
            raise ValueError(f"Unknown [air] key {', '.join(unknown)}. Use source and optional folder.")
        if values.get("source") != "hrrr":
            raise ValueError('[air] source must be "hrrr".')
        if "folder" in values and (not isinstance(values["folder"], str) or not values["folder"].strip()):
            raise ValueError("[air] folder must be a nonempty directory path.")
        return values


class WindConfig(BaseModel):
    """ Wind averaging configuration. """
    avg_method: str= Field("legacy_scalar", description="Wind averaging: 'legacy_scalar' or 'vector'")
    calm_threshold_mps: float = Field(0.2, ge=0.0, description="Calm threshold; direction becomes NaN below this speed")

    @field_validator("avg_method")
    @classmethod
    def _check_method(cls, v: str) -> str:
        allowed = ["legacy_scalar", "vector"]
        if v not in allowed:
            raise ValueError(f"wind.avg_method must be one of {allowed}")
        return v

class RequiredConfig(BaseModel):
    """Required Metforce configuration parameters"""

    latitude: float = Field(..., description="Latitude of the location")
    longitude: float = Field(..., description="Longitude of the location")
    elevation: float = Field(..., description="Elevation of the location")
    start_range: str = Field(
        ...,
        description="Start date of the meteorological data in '%Y-%m-%d %H:%M' format",
    )
    end_range: str = Field(
        ...,
        description="End date of the meteorological data in '%Y-%m-%d %H:%M' format",
    )

    @field_validator("start_range", "end_range", mode="before")
    @classmethod
    def parse_dates(cls, v):
        try:
            return datetime.strptime(v, "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M")
        except ValueError:
            raise ValueError("Incorrect date format, should be YYYY-MM-DD HH:MM")


class OptionalConfig(BaseModel):
    # Optional parameters
    outfile: Optional[str] = Field(
        "test.met", description="Filename of the output file"
    )
    metfile: Optional[str] = Field("met", description="Path to the met excel file")
    location_name: Optional[str] = Field(None, description="Name of the location - this can be any colloquial name as it is only used for the header of the output file")
    tmp_grib_folder: Optional[str] = Field(
        "~/tmp_metdata_folder", description="Path to the temporary grib folder"
    )
    cleanup_folder: Optional[bool] = Field(
        False, description="Whether to cleanup the temporary grib folder"
    )
    freq: Optional[str] = Field(
        "1h", description="Frequency of the meteorological data"
    )
    pull_nldas2: Optional[bool] = Field(
        False,
        description="Whether to pull the NLDAS2 files from the internet if dates missing from met station",
    )
    interp_method: Optional[str] = Field(
        "time", description="Interpolation method for missing data"
    )
    metstation_freq: Optional[str] = Field(
        # https://pandas.pydata.org/pandas-docs/stable/user_guide/timeseries.html#timeseries-offset-aliases
        "5min",
        description="Frequency of the met station data",
    )
    wind_roughness: float = Field(
        DEFAULT_ROUGHNESS,
        description="Roughness length of the ground in meters or as a name, for the wind at 2 m from a weather model",
    )

    @field_validator("wind_roughness", mode="before")
    @classmethod
    def _in_meters(cls, value: Any) -> float:
        return roughness_length(value)

    @model_validator(mode="before")
    @classmethod
    def fill_optional(cls, values: dict[str, Any]) -> dict[str, Any]:
        incoming = dict(values or {})
        if not incoming:
            logger.info("No optional parameters specified, using defaults")
            incoming = dict(default_optional_met)

        # apply defaults for any missing keys
        for k, v in default_optional_met.items():
            if k not in incoming:
                logger.debug(f"Parameter {k} missing; using default")
                incoming[k] = v

        logger.debug(f"Optional parameters: {incoming}")
        return incoming


class ParametersConfig(BaseModel):

    parameters: Optional[Parameters] = Field(
        None, description="Dictionary of parameters to pull from which model"
    )

    @field_validator("parameters", mode="before")
    @classmethod
    def _convert_parameter_configs(cls, v: Any) -> Any:
        """ Convert ParameterConfig objects to dicts before field validation """
        if v is None:
            return v
        if not isinstance(v, dict):
            return v
        normalized = {}
        for k, v in v.items():
            if isinstance(v, ParameterConfig):
                normalized[k] = v.model_dump(exclude_none=True)
            else:
                normalized[k] = v

        return normalized

    @model_validator(mode="before")
    @classmethod
    def _normalize_parameters(cls, values: dict[str, Any]) -> dict[str, Any]:
        """ Validate parameter dict structures """
        vals = dict(values or {})
        params = vals.get("parameters")

        if params is None or not isinstance(params, dict):
            return vals

        for param_name, param_config in params.items():
            if isinstance(param_config, dict):
                try:
                    ParameterConfig(**param_config)
                except Exception as e:
                    logger.warning(f"Parameter '{param_name}' validation warning: {e}")

        return vals



class MetforceConfig(BaseModel):
    """Metforce configuration class"""

    required: RequiredConfig
    optional: OptionalConfig
    parameters: ParametersConfig
    wind: WindConfig = Field(default_factory=WindConfig)
    output: OutputConfig = Field(default_factory=OutputConfig)
    air: AirConfig | None = None

    @model_validator(mode="before")
    @classmethod
    def fill_in_default_met(cls, values: Dict[str, Any]) -> Dict[str, Any]:
        vals = dict(values or {})
        parameters = vals.get("parameters")
        metfile = (vals.get("optional") or {}).get("metfile") if vals.get("optional") else None

        # If no parameters but metfile provided -> default met (station)
        if parameters is None and metfile:
            logger.info("No parameters specified, using default met parameters")
            vals["parameters"] = default_met
            parameters = vals["parameters"]

        # If neither parameters nor metfile -> GRIB/NLDAS defaults
        if parameters is None:
            logger.info("No parameters specified and no metfile; using NLDAS2 defaults, with wind and longwave from HRRR")
            vals["parameters"] = default_met_grib
            parameters = vals["parameters"]

        # The entries below are changed, and the defaults have to stay as they are.
        parameters = {name: dict(settings) for name, settings in parameters.items()}

        # Fill missing parameter entries
        for p in list(default_met.keys()):
            if p not in parameters:
                logger.debug(f"Parameter {p} missing; using default")
                parameters[p] = dict(default_met[p])

        # One calculation gives direct and diffuse, so a part without a source follows the other one.
        direct, diffuse = parameters["direct_shortwave"], parameters["diffuse_shortwave"]
        if diffuse.get("source") is None and str(direct.get("source")).lower().startswith(("pvlib_", "global_")):
            diffuse["source"] = direct["source"]
        elif direct.get("source") is None and str(diffuse.get("source")).lower().startswith("pvlib_"):
            direct["source"] = diffuse["source"]
        elif direct.get("source") is None and str(diffuse.get("source")).startswith("global_"):
            raise ValueError(f'diffuse_shortwave has source = "{diffuse["source"]}", but direct_shortwave has no source. '
                             'The share of the direct part decides a fixed split. Give direct_shortwave a source, '
                             'such as "global_80%".')

        # Without a station, speed and direction are of one model, so the one without a source follows the other one.
        if not metfile:
            wind = parameters["wind_speed"], parameters["wind_direction"]
            named = wind[0].get("source") or wind[1].get("source")
            for part in wind:
                part["source"] = part.get("source") or named

        # Fill per-parameter source/key/fraction defaults
        for param, settings in parameters.items():
            source = settings.get("source")
            if source is None:
                settings["source"] = default_met_sources[param]
                if not metfile:
                    settings["source"] = default_model_sources.get(param, settings["source"])
            if settings["source"] == "met" and not settings.get("key"):
                settings["key"] = default_met_keys[param]
            if source == "global_fraction" and settings.get("fraction") is None:
                settings["fraction"] = default_global_fraction[param]["fraction"]
            if source == "global_coszenith" and param == "direct_shortwave" and settings.get("fraction") is None:
                settings["fraction"] = default_global_coszenith[param]["fraction"]
            if settings["source"] == "hrrr" and param not in hrrr_parameters:
                raise ValueError(f'source = "hrrr" works for {", ".join(hrrr_parameters)} only, not for {param}.')
            parameters[param] = settings

        if "wind_roughness" in (vals.get("optional") or {}) and parameters["wind_speed"]["source"] == "met":
            logger.warning("wind_roughness is not used: the wind speed comes from the station and stays as it was measured.")

        # Ensure nesting matches ParametersConfig shape
        vals["parameters"] = {"parameters": parameters}
        return vals


def parse_config(file_path: str) -> MetforceConfig:
    """Parse the configuration file"""
    logger.info(f"Parsing configuration file at {file_path}")
    try:
        config = toml.load(file_path)
        return MetforceConfig(**config)
    except Exception as e:
        logger.error(f"Error parsing configuration file: {e}")
        raise e
