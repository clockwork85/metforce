## Configuration

Configuration of MetForce is done through a `toml` file. Below is a description of how to set it up. The blocks show single settings and do not form one file. `config/test_met.toml` is a complete example.

### Required Parameters

This section sets up basic geographic and time information. All fields are required.

- `latitude` : Latitude of the location in degrees.
- `longitude` : Longitude of the location in degrees.
- `elevation` : Elevation of the location in meters.
- `start_range` : The start date and time for the data range (in UTC).
- `end_range` : The end date and time for the data range (in UTC).

```toml
[required]
latitude = 39.1
longitude = -98.3
elevation = 450
start_range = "2020-01-27 00:00"
end_range = "2020-01-27 06:00"
```

### Optional Parameters

This section sets up additional optional information.

- `outfile` : Name of the output file. Default is `test.met`.
- `metfile` : Path to the input meteorological station data file. No default value.
- `metstation_freq` : Time step of the station file. Uses [pandas offset aliases](https://pandas.pydata.org/pandas-docs/stable/user_guide/timeseries.html#timeseries-offset-aliases). Default is `5min`. If the most common time between readings in the file is another one, metforce warns. It then uses the time in the file for precipitation, so that each reading counts once, and the shorter of the two for everything else. Gaps are filled, and in a file whose interval changes some readings can be skipped or counted twice. metforce warns if this changes the precipitation of the run by more than 2%.
- `location_name` : Name of the location. No default value.
- `tmp_grib_folder` : Folder for the downloaded NLDAS-2 files. HRRR downloads go to a folder beside it, with `-hrrr` added to its name. Default is `~/tmp_grib_folder`.
- `cleanup_folder` : If `true`, the NLDAS-2 files are downloaded into a temporary folder inside `tmp_grib_folder`, and that folder is removed when they have been read or the run fails. Other files in `tmp_grib_folder` are kept, and files of earlier runs are not used. Default is `false`, which keeps the downloads so that the next run can use them. HRRR downloads are always kept.
- `freq` : Time step of the output data. Default is `1h`. A row describes the weather at its time: station readings are averaged from half a step before it to half a step after it. With steps of several whole hours, every hour is calculated first. Each row then has the total precipitation and the averages of its hours, beginning with its own. `zenith` and `azimuth` are those of the row's first hour. For AdH use `1h` or shorter. See [What each row means](docs/What_Each_Row_Means.md) and [Data Columns and Units](README.md#data-columns-and-units).
- `pull_nldas2` : If `true`, NLDAS-2 files are downloaded for every parameter with `source = "nldas2"`. Default is `false`, and a run that needs NLDAS-2 then stops. NLDAS-2 has one value for each whole hour, so start on a whole hour and use a `freq` of whole hours, such as `1h`, or `3h` if the file is not for AdH.
- `interp_method` : Desired method for interpolation. Default is `time`. You can use any of the [pandas interpolation methods](https://pandas.pydata.org/pandas-docs/stable/reference/api/pandas.DataFrame.interpolate.html#pandas.DataFrame.interpolate).
- `wind_roughness` : The ground around the site, as a name such as `"grass"` or a roughness length in meters. It is used for the wind speed at 2 m if that comes from NLDAS-2 or HRRR. Default is `0.34`. See [Wind at 2 m](#wind-at-2-m).

```toml
[optional]
outfile = "test.met"
metfile = "data/my_station.xlsx"
metstation_freq = "5min"
location_name = "My station"
tmp_grib_folder = "~/tmp_grib_folder"
cleanup_folder = false
freq = "1h"
pull_nldas2 = true
interp_method = "time"
```

### Parameters Configuration
This section configures the data sources for each parameter.

Each parameter has a `source` option:

- `nldas2` : `pressure`, `temperature`, `relative_humidity`, `wind_speed`, `wind_direction`, `precipitation`, `global_shortwave` and `downwelling_lwir`.
- `met` : A column of the station file.
- `hrrr` : `downwelling_lwir`, `wind_speed` and `wind_direction`.
- `brunt` : `downwelling_lwir` of a clear sky, calculated from `temperature` and `relative_humidity`. The longwave of clouds is not included.
- `pvlib` : `zenith` and `azimuth`.
- `pvlib_dirindex`, `pvlib_dirint`, `pvlib_disc` or `pvlib_erbs` : `direct_shortwave` and `diffuse_shortwave`, calculated from `global_shortwave`. Give both the same source unless the station measured one of them. If only one of them has a `pvlib` source, the other one follows it. Two different calculations stop the run.
- `global_80%` for `direct_shortwave` with `global_20%` for `diffuse_shortwave` : A fixed split of the horizontal irradiance. The percentage of `direct_shortwave` decides both. The NetCDF file also has the direct part facing the sun, which can be far too high when the sun is low. This split does not work beside a measured direct part.

Of the three shortwave columns, a station file needs only `global_shortwave` with the default settings, which calculate the direct and diffuse parts. If the station measured a part, give that part `source = "met"` to use it. A measured direct part must be direct normal irradiance, as a sensor that follows the sun measures it. The `.met` file then has the part of it that falls on flat ground, see [Data Columns and Units](README.md#data-columns-and-units). Averages below zero become zero. A measured part and a calculated part do not have to add up to the measured total.

Each parameter also has an optional `key` option which can be used to override the default column name.

```toml
[parameters.pressure]
source = "met"

[parameters.temperature]
source = "nldas2"
```

## Default Settings

If an optional argument is not provided, these are the defaults:

| Parameter       | Default             |
|-----------------|---------------------|
| outfile         | "test.met"          |
| metfile         | None                |
| metstation_freq | "5min"              |
| tmp_grib_folder | "~/tmp_grib_folder" |
| cleanup_folder  | False               |
| freq            | "1h"                |
| pull_nldas2     | False               |
| interp_method   | "time"              |
| wind_roughness  | 0.34                |

These are the default data sources for each parameter if you leave something under parameters blank.
Without a `metfile`, no station has measured the wind or the longwave, so `wind_speed`, `wind_direction` and
`downwelling_lwir` are then `"hrrr"`:

| Parameter         | Default Source   |
|-------------------|------------------|
| pressure          | "met"            |
| temperature       | "met"            |
| relative_humidity | "met"            |
| wind_speed        | "met"            |
| wind_direction    | "met"            |
| precipitation     | "met"            |
| global_shortwave  | "met"            |
| diffuse_shortwave | "pvlib_dirindex" |
| direct_shortwave  | "pvlib_dirindex" |
| downwelling_lwir  | "met"            |
| zenith            | "pvlib"          |
| azimuth           | "pvlib"          |

These are the default sources without a `metfile` and without a `[parameters]` section. NLDAS-2 also needs `pull_nldas2 = true`:

| Parameter         | Source           |
|-------------------|------------------|
| pressure          | "nldas2"         |
| temperature       | "nldas2"         |
| relative_humidity | "nldas2"         |
| wind_speed        | "hrrr"           |
| wind_direction    | "hrrr"           |
| precipitation     | "nldas2"         |
| global_shortwave  | "nldas2"         |
| diffuse_shortwave | "pvlib_dirindex" |
| direct_shortwave  | "pvlib_dirindex" |
| downwelling_lwir  | "hrrr"           |
| zenith            | "pvlib"          |
| azimuth           | "pvlib"          |

### Wind at 2 m

The `.met` file has the wind speed at 2 m, but the weather models give it at 10 m. The ground slows the wind near it, and
rough ground slows it more. For wind from NLDAS-2 or HRRR, tell metforce what the ground is like. Copy these lines into
your `[optional]` section and remove the `#` from one of them:

```toml
# wind_roughness = "water"       # open water
# wind_roughness = "bare"        # bare soil, mud or snow, without plants
# wind_roughness = "grass"       # open, flat land with grass and few obstacles
# wind_roughness = "low crops"   # low crops, a large obstacle here and there
# wind_roughness = "high crops"  # high crops, scattered obstacles
# wind_roughness = "bushes"      # bushes, parkland, many obstacles
# wind_roughness = 0.05          # or your own value in meters
```

| Name           | Roughness length | Wind at 2 m, if it is 10 m/s at 10 m |
|----------------|------------------|--------------------------------------|
| `"water"`      | 0.0002 m         | 8.5 m/s                              |
| `"bare"`       | 0.005 m          | 7.9 m/s                              |
| `"grass"`      | 0.03 m           | 7.2 m/s                              |
| `"low crops"`  | 0.1 m            | 6.5 m/s                              |
| `"high crops"` | 0.25 m           | 5.6 m/s                              |
| `0.34`         | 0.34 m           | 5.2 m/s                              |
| `"bushes"`     | 0.5 m            | 4.6 m/s                              |

The names and their values are classes 1 to 6 of the table of the World Meteorological Organization (WMO-No. 8, Volume I,
Chapter 5, annex). Choose the ground that covers most of the area around the site, above all where the wind comes from.
Your own value can be from 0.0001 to 0.5.

- **The default is 0.34.** metforce has always used it, so the step from 10 m to 2 m stays as it was in older files. It is
  not a recommendation: for open land with short grass, `"grass"` fits better.
- **The last three rows are rough values.** The calculation is made for plants that are much lower than 2 m. Among high crops
  or bushes, the real wind at 2 m is probably weaker than in the table.
- **Only the step from 10 m to 2 m is calculated for your ground.** The model's wind at 10 m belongs to the ground of its own
  grid cell. That is about 3 km wide in HRRR. NLDAS-2 has points every 12.5 km, but takes its wind from a model with 32 km
  cells. If the site is more sheltered or more open than its surroundings, the wind can still be far off.
- **There is no name for forest or a town,** and numbers above 0.5 are refused. Between trees or buildings, the wind at
  2 m depends on the place and cannot be calculated from the wind at 10 m. Use a measurement there.
- **Wind from a station is not changed.** It has to be measured at 2 m.
- The calculation is for a wind that is not changed by strong heating or cooling of the ground. On calm, sunny days and
  clear nights the real wind at 2 m can be different.

Without a `metfile`, the wind comes from the HRRR weather model, which has a 3 km grid. A station's own measurement stays the
default when there is one. Until December 27, 2026, the default without a station was NLDAS-2. To use NLDAS-2, name it for both:

```toml
[parameters.wind_speed]
source = "nldas2"

[parameters.wind_direction]  # AdH does not use the direction
source = "nldas2"
```

If you name only one of the two and have no `metfile`, the other one follows it. The other weather parameters then need a
source too: a missing one, such as `temperature`, gets `"met"`, and the run stops. Of these, only the wind and the longwave
can be left out. [config/test_met.toml](config/test_met.toml) names a source for every parameter, with NLDAS-2 for the wind.

With NLDAS-2 for both and the same `wind_roughness`, you get the wind speeds of an older file with hourly rows again. Other
columns can differ, see the notes on older files in the [README](README.md#data-columns-and-units).

HRRR is the default because it had the smaller typical difference from measurements. HRRR and NLDAS-2 were compared with the
wind at 10 m at the seven SURFRAD stations of NOAA, on 37 days from 2021 to 2024. The table has the differences from the
measured wind: the root mean square in m/s, and the average as a share of the measured average. All stations together have
2,023 hours.

| Station                    | Measured, m/s | Root mean square, HRRR | Root mean square, NLDAS-2 | Average, HRRR | Average, NLDAS-2 |
|----------------------------|---------------|------------------------|---------------------------|---------------|------------------|
| Bondville, Illinois        | 4.79          | 1.07                   | 1.45                      | -13%          | -11%             |
| Boulder, Colorado          | 3.41          | 2.17                   | 2.35                      | -26%          | +12%             |
| Desert Rock, Nevada        | 4.12          | 1.51                   | 2.39                      | -2%           | -34%             |
| Fort Peck, Montana         | 4.02          | 1.52                   | 2.00                      | -10%          | -7%              |
| Goodwin Creek, Mississippi | 1.98          | 1.46                   | 2.33                      | +51%          | +97%             |
| Penn State, Pennsylvania   | 3.12          | 1.36                   | 2.33                      | -1%           | +56%             |
| Sioux Falls, South Dakota  | 4.02          | 1.18                   | 1.56                      | +13%          | +18%             |
| All seven                  | 3.64          | 1.51                   | 2.09                      | -2%           | +10%             |

HRRR had the smaller root mean square at all seven stations, but its average is not the closer one everywhere. Seven
stations do not show which model is closer at your site. The wind at 2 m was not compared, because these stations do not
measure it.

The rules for places, dates and missing hours are the same as for the longwave below. Between whole hours, the speed lies
on a straight line. HRRR gives its wind along its own grid, and metforce turns the direction to true north.

### Longwave From the Sky

`downwelling_lwir` can come from the HRRR weather model:

```toml
[parameters.downwelling_lwir]
source = "hrrr"
```

This is the total longwave that HRRR gives at the nearest point of its 3 km grid,
with its clouds. It is the default when there is no `metfile`. A station's own
measurement stays the default when there is one. For NLDAS-2, write
`source = "nldas2"`.

HRRR has a new value every hour. NLDAS-2 longwave changes only every 3 hours.
Both were compared with measurements at the seven SURFRAD stations of NOAA, eight
hours on every tenth day from 2021 to 2024. The table has the differences at the
nearest grid point in W/m². A clear hour has at most 5% cloud in HRRR.

| Hours          | Root mean square, HRRR | Root mean square, NLDAS-2 | Average, HRRR | Average, NLDAS-2 |
|----------------|------------------------|---------------------------|---------------|------------------|
| Clear (3,661)  | 19.4                   | 24.1                      | -11.5         | -6.9             |
| Cloudy (4,425) | 24.7                   | 27.9                      | -9.2          | -8.5             |

HRRR had the smaller root mean square in clear hours at all seven stations, and
in cloudy hours at six. Its average is too low. Part of that comes from one
station: at Desert Rock, Nevada, both sources were about 27 W/m² low until April
2023 and about 10 after that, so its sensor probably read too high. Without those
months, the clear hours have a root mean square of 16.3 for HRRR and 22.4 for
NLDAS-2, and an average of -9.4 and -3.8.

The stations are all in the continental United States, none of them on the Gulf
coast. HRRR before December 2020 was an older version and was not compared. If a
station near the site measured longwave, use its values instead.

With a `freq` below one hour, values between whole hours lie on a straight line.
HRRR covers the continental United States. Its files have longwave from August 23,
2016, 14:00 UTC. Some hours are missing until July 2018: about one in ten in the
first four weeks, fewer later, and about three days in November 2016. A site
outside it, an earlier start or a missing hour stops the run with a message. No
hour is filled in or taken from another source.

The downloads are small and need no account. They are kept in the same folder as
those of the air profiles below.

### Optional Hourly Air Profiles

Add this section to download hourly profiles of height, pressure, temperature,
and relative humidity from the NOAA High-Resolution Rapid Refresh (HRRR) model:

```toml
[air]
source = "hrrr"
folder = "my-site-air"
```

The optional `folder` path follows the same rule as `outfile`. A relative path
starts in the working directory. The default is the output file name without
its extension, plus `-air`, in the same directory as the output file.

With `[air]`, every output format writes one profile CSV per hour and an
`hours.csv` index in this folder. A `.met` file keeps its usual surface data
format. A `.nc` file also carries the profiles and index data in its `air`
group. The hours run from the whole UTC hour at or before `start_range` to the
whole UTC hour at or after `end_range`, regardless of `freq`. The comparison
temperature in the index is blank when there is no weather row at that hour.

HRRR profiles cover the continental United States and describe clear air
only. Cloud cover in the index is informational. Tiles are available from about
August 2018, and full GRIB files from August 2014, with gaps in the first
months. HRRR downloads are kept in a
sibling of `tmp_grib_folder` with `-hrrr` added to its name. For example,
`cache` uses `cache-hrrr` for HRRR. The `cleanup_folder` setting does not
remove these kept HRRR downloads. Air settings, site coverage, and the tile
decoder are checked before weather processing. A download problem happens after the weather files are written.
Missing or rejected hours produce a nonzero exit status after the other
available profiles are written. When no profiles are written, the NetCDF
file has no air group.
