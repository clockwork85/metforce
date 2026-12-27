# What each row means

**Read this before you add a data source, a calculated column or an output format.** Every column has to follow the same
rule. If one does not, the file looks normal but its values are wrong.

## The rule

**A row belongs to its time.** The row of 15:00 describes the weather at 15:00, not the hour that begins or ends there. The
programs that read the file rely on this: they draw a line from one row to the next, and use the sun's position of the row.

| Source | What the row of 15:00 has, with hourly rows |
|---|---|
| Sun's position | The position at 15:00 |
| NLDAS-2, except precipitation | The value at 15:00. The NLDAS-2 files say `time: point` |
| NLDAS-2 precipitation | **Exception:** the total from 14:00 to 15:00, as NLDAS-2 gives it |
| HRRR longwave, wind and air profiles | The value at 15:00 |
| Station, except precipitation | The average of the readings after 14:30, up to and including 15:30 |
| Station precipitation | The total of the same readings |
| Direct and diffuse sunlight, if calculated | Split from the row's total sunlight with the row's sun position |
| Direct and diffuse sunlight, if measured | Like every other station column |

With other steps, a station row takes half a step on each side: 15 minutes with half-hour rows. Steps of several whole hours
are different, see below.

A station reading is taken as the average, or the total, of the time that ends at its time stamp. Most data loggers write it
that way. The last reading of the interval therefore counts, and the first one does not.

## Why the average is centered

Until December 26, 2026, a station row had the average of the hour **after** its time. The 15:00 row had the sunlight from
15:00 to 16:00 but the sun's position at 15:00. In the afternoon the sun is lower during most of that hour, so the
weaker light looked like haze, and the direct part came out too small. In the morning it was the other way around.

This is the difference from one-minute measurements at the NOAA station Goodwin Creek, Mississippi, October 13 to 29, 2022.
metforce made hourly rows from a five-minute station file, with the default split. The rows were then read as a heat program
does, on a line from one row to the next.

| Column | Hour after the row: average / rms | Centered: average / rms |
|---|---:|---:|
| Direct beam before noon, W/m² | -20 / 190 | -45 / 166 |
| Direct beam after noon, W/m² | -276 / 361 | -79 / 169 |
| Diffuse sunlight, W/m² | 56 / 84 | 17 / 42 |
| Air temperature, °C | 0.0 / 0.70 | 0.0 / 0.28 |
| Relative humidity, % | 0.0 / 3.2 | 0.0 / 1.4 |
| Longwave, W/m² | 0.0 / 5.6 | 0.0 / 3.9 |

- The direct beam is `Direct` on flat ground divided by the cosine of `Zenith`, as AdH calculates it, and at most 1367 W/m².
- Sunlight is compared for each minute with the sun more than 1 degree above the horizon. Noon is 18:00 UTC.
- Temperature, humidity and longwave are compared with the five-minute average around each minute.
- The table does not say where the rest of the difference comes from. The split is one source, and hourly rows are another.

Changing only the sun's position to the middle of the hour is not enough: the reader would still have the wrong time for
every other column.

**Older files:** a file made from a station before that date cannot be corrected afterward. Make it again. The change did not
touch the values from NLDAS-2, or those from a station with one reading for each row, at the time of the row, if
`metstation_freq` matches it. In NetCDF files, `time_bnds` is different in every file.

## How station readings become rows

1. **The readings are put on regular times,** on a line between two readings. The spacing is `metstation_freq`, or the most common
   spacing in the file if that is shorter. Gaps between two readings are filled in this way. A blank at the end of the file gets the
   last value before it.
2. **Precipitation uses the most common spacing in the file,** so that each reading counts once. If the file has a reading every hour
   and `metstation_freq` is `5min`, the 15:00 row has the precipitation of the 15:00 reading, but the average of five-minute
   temperatures on the lines around 15:00.
3. **The rows are averaged or added up** as in the table above.
4. **A reading at an odd time** is used only for the lines beside it. The end of the file is different: rows after the last regular
   time have the average or total of all readings in them, as they are. In a file with changing spacing, some precipitation can be lost or counted more than once. metforce warns if
   the total of the run changes by more than 2%.
5. **A row without a value stops the run,** and the column is named.

## Other rules

- **Sunlight is split at the time of each hour or shorter step.** First the total is averaged for that time, then it is split with
  the sun's position at that time. Parts that the station measured are not split.
- **Steps of several whole hours combine hours.** Each hour follows the rule above, sunlight split included. The row has the
  average of its hours, or the total for precipitation, beginning with its own. The 15:00 row with 3-hour steps has the hours
  15, 16 and 17, and the sun's position at 15:00. Such a row no longer describes one moment. Use hourly or shorter steps
  for AdH and the other heat programs.
- **The NetCDF file has the interval of each row in `time_bnds`.** For hourly and shorter steps it is centered: 14:30 to 15:30 for
  the 15:00 row. For the 3-hour row above it is 14:30 to 17:30. `cell_methods` says `point` for values that belong to one
  moment, `mean` for averages and `sum` for totals.
- **NLDAS-2 precipitation does not follow `time_bnds`.** The hourly 15:00 row has 14:00 to 15:00, and the 3-hour row has 14:00 to 17:00.
  With half-hour steps, the 15:00 row has the total of the whole hour, and the 14:30 row has 0. A comment in the NetCDF file says so.
- **The sun's position is calculated for whole minutes.** With steps such as `90s`, a row at 15:01:30 has the position at 15:01.
  The `.met` file has no seconds either.

What the columns contain, and how AdH reads them, is in [Data Columns and Units](../README.md#data-columns-and-units).

## Before you add something

1. **Which time does the new value belong to?** It can be one moment, the hour before, the hour after, or a total. Read it in the
   description of the data (`cell_methods` in a NetCDF file), and check it against something you know, such as a
   measurement or the time of the highest sun on a clear day. Do not guess it from the name.
2. **Bring it to the rule where it is read,** in the module of its source. Nothing later knows where a value came from.
3. **Is it an amount or a rate?** Amounts are added up and count once. Rates are averaged.
4. **What do longer steps do with it?** `combine_hours` in `metforce/processing/util.py` averages every column it does not
   know. That is wrong for amounts and directions.
5. **What happens if it is missing?** A row without a value has to stop the run, not become 0.
6. **What does the NetCDF file say about it?** `cell_methods` has to be right for the new source, see `_describe_row_times`.
7. **Add it to the test** `test_every_source_gives_the_value_at_the_time_of_its_row` and to the table above.

To change the rule itself, measure the effect first. Then change the code, `time_bnds`, the tests and this page together.

## Where the rule is in the code

| Part | Place |
|---|---|
| Station averages | `for_each_row` in `metforce/processing/metstation.py` |
| Steps of several hours | `hours_within` and `combine_hours` in `metforce/processing/util.py` |
| Split of the sunlight | `process_global_data` in `metforce/processing/derived_data.py` |
| Interval in the NetCDF file | `time_bnds` in `metforce/output.py` |
| Average or one moment in the NetCDF file | `_describe_row_times` in `metforce/output.py` |
| Tests | `tests/processing/test_output_steps.py` |
