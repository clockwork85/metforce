# MetForce

METeorological data Acquisition for FORCing Environmental models.

## Introduction

MetForce is a tool for data acquisition and manipulation from different data sources to generate meteorological 
data for environmental models. 
It strongly emphasizes the correct handling of UTC time and expects all input and output in this universal standard.

## Installation

Please follow the instructions provided in the [INSTALLATION.md](INSTALLATION.md) file.

## Data Sources and Configuration

Data generation primarily comes from three sources:

1. **Meteorological weather stations:** Data from local weather stations provide detailed and accurate meteorological data.

2. **NASA NLDAS Data:** The North American Land Data Assimilation System (NLDAS) is a collaboration project between NASA and several other organizations to provide high-quality, high-resolution data on various environmental and meteorological variables over North America.

3. **NOAA HRRR Data:** The High-Resolution Rapid Refresh (HRRR) is a weather model for the continental United States with a 3 km grid. Without a weather station, the wind and the longwave from the sky come from it by default.

Additionally, MetForce utilizes PVLib, a popular open-source library, to calculate zenith and azimuth data. 

All these data sources and their specifics are controlled using a `.toml` configuration file, which provides great flexibility in defining the data sources for each variable, the priority of the data sources, and other specific settings for each source.

## Features

* **Versatile Data Source Mapping:** MetForce allows each column to be assigned to any data source that supports it (e.g., NLDAS-2, HRRR, met stations, pvlib, or derived from another column). This versatility allows you to create comprehensive datasets, which incorporate the best-available data from a variety of sources.

* **Flexible Interpolation:** Utilizing the power of pandas DataFrames, MetForce lets you apply any pandas-based interpolation on the input data. The default is time interpolation, a form of linear interpolation considering time, but you can use any method that fits your specific needs.

* **Embedded Metadata:** To make the output files more understandable and self-contained, MetForce includes useful metadata in the met files. This metadata includes information on the data sources, the interpolation methods used, and other relevant information about how the data was generated.

## Radiation Estimation

Direct and Diffuse Shortwave Radiation are by default calculated from the Global Radiation with the `dirindex` method of pvlib. Measurements of a station can be used instead. [CONFIGURATION.md](CONFIGURATION.md) lists the other methods.

## Data Columns and Units

Each row describes the weather at its time. [What each row means](docs/What_Each_Row_Means.md) has the rules for this, and what to
check before you add a data source or a column.

Each data column in the dataset is associated with a specific unit. The following table provides a mapping of the columns to their units:

| Column Key (toml) | Column Name (met) | Unit |
|-------------------|-------------------| --- |
| day               | Day               | Julian Day (j) |
| hour              | Hr                | Hour (-) |
| minute            | Min               | Minute (-) |
| pressure          | Press             | Millibar (mbar) |
| temperature       | Temp              | Degrees Celsius (°C) |
| relative_humidity | RH                | Percent (%) |
| wind_speed        | WndSpd            | Meters per Second (m/s), at 2 m above the ground |
| wind_direction    | WndDir            | Degrees (°), where the wind comes from, clockwise from true north |
| visibility        | Vis               | Meters (m) |
| aerosol           | Aer               | Meters (m) |
| precipitation     | Precip            | Millimeters (mm) |
| cloud_cover_1     | CC1               | No Units (-) |
| cloud_cover_2     | CC2               | No Units (-) |
| cloud_cover_3     | CC3               | No Units (-) |
| cloud_cover_4     | CC4               | No Units (-) |
| cloud_cover_5     | CC5               | No Units (-) |
| cloud_cover_6     | CC6               | No Units (-) |
| cloud_cover_7     | CC7               | No Units (-) |
| global_shortwave  | Global            | Watts per Square Meter (W/m²) |
| direct_shortwave  | Direct            | Watts per Square Meter (W/m²) on flat ground |
| diffuse_shortwave | Diffuse           | Watts per Square Meter (W/m²) |
| downwelling_lwir  | LWdwn             | Watts per Square Meter (W/m²) |
| zenith            | Zenith            | Degrees (°) |
| azimuth           | Azimuth           | Degrees (°) |

The table has the order of the columns in the `.met` file. AdH reads them by their position.

**Direct in the `.met` file.** The `.met` file follows AdH, which expects direct sunlight on flat ground and divides it by
the cosine of `Zenith` itself. So `Global` = `Direct` + `Diffuse`, unless the station measured the parts. The NetCDF file has
the direct sunlight both ways: on flat ground and facing the sun (DNI).

**Use hourly or shorter steps for AdH.** In longer steps, `Direct` is the average of several hours, but `Zenith` is that of the
first hour. AdH then calculates wrong direct sunlight, most of all in the morning and evening.

**Direct in older files.** Files made between September 23, 2025 and December 26, 2026 can have the value facing the sun in the
`.met` file, and so can older files with direct sunlight measured by a sensor that follows the sun. AdH then gets too much
sunlight. In a correct file with calculated parts, `Direct` + `Diffuse` gives `Global`. To correct a file with steps of an hour or
shorter, multiply `Direct` by the cosine of `Zenith`, and use 0 where `Zenith` is 90 or more.

**Wind direction in older files.** Until December 26, 2026, the wind direction taken from NLDAS-2 was where the wind blows to,
in the `.met` and the NetCDF file. To correct an older file, add 180 degrees and subtract 360 from values of 360 or more. Leave
rows without wind at 0. Rows with wind from exactly north or south cannot be corrected: they had 90 or 270 degrees.
Directions from a station file were always written as measured.

**Converted files.** Until December 26, 2026, a `.met` file converted from NetCDF had no cloud columns, so AdH read the columns
after them wrong. Convert such a file again.

**Pressure in older files.** Until the fix of November 27, 2026, pressure taken from NLDAS-2 (GRIB or NetCDF) was written in
kilopascals (about 100.8) under the `mbar` heading. Station barometer pressure was always written in mbar. To correct an
older file whose `Press` values are near 100 instead of near 1000, multiply that column by 10.

## Column Keys

Some column keys in the dataset are derived while others are static (legacy ADH columns). The following table provides 
a mapping of the columns that are being generated by MetForce, and the default column keys that are used when searching 
the met station data (this can be changed in the configuration toml file based on your needs).

| Column Key (toml) | Column Name (met) |
|-------------------|-------------------|
| pressure          | BP_mbar           |
| temperature       | AirT_2M           |
| relative_humidity | RH_2M             |
| wind_speed        | Wind_Spd_2M       |
| wind_direction    | Wind_Dir_2M       |
| precipitation     | Precip_Tot        |
| global_shortwave  | PSP_Total         |
| diffuse_shortwave | Diffuse           |
| direct_shortwave  | Direct            |
| downwelling_lwir  | PIR_Flux          |
| zenith            | ZenDeg            |
| azimuth           | AzDeg             |

## Configuration

For more details on the configuration file, please refer to the [CONFIGURATION.md](CONFIGURATION.md) file.

## Usage

After installing MetForce and creating a toml configuration file, you can run MetForce using the following command:

```bash
metforce.py /path/to/config.toml
```

### Wind at 2 m

Without weather station data, the wind comes from the HRRR weather model by default. Wind from HRRR or NLDAS-2 is calculated
from 10 m down to 2 m, and the ground decides how much slower it is there. Set `wind_roughness` to a name such as `"grass"`.
See [CONFIGURATION.md](CONFIGURATION.md#wind-at-2-m) for the names and for wind from NLDAS-2.

### Longwave From the Sky

Without weather station data, the longwave from the sky comes from the HRRR weather
model by default. See [CONFIGURATION.md](CONFIGURATION.md) to choose another source.

### Hourly Air Profiles

To add hourly HRRR air profiles to a weather run, put this in its TOML file:

```toml
[air]
source = "hrrr"
```

Run `python metforce.py site.toml` as usual. Each output format writes a folder
of hourly tables and an `hours.csv` index. The `.met` format stays the same,
and the `.nc` file also stores the profiles in its `air` group. To convert
that file to `.met` and recover the same tables, run:

```bash
python scripts/convert_nc_to_met.py site.nc --air site-air
```

The profiles describe clear air over the continental United States. HRRR
tiles are available from about August 2018, and full GRIB files from
August 2014, with gaps in the first months.
See [CONFIGURATION.md](CONFIGURATION.md) for folder and cache settings.
