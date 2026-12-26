import pytest
import xarray as xr

from metforce.processing.grib import get_wind_direction
from metforce.processing.nldas2 import get_wind_direction_nldas2


@pytest.mark.parametrize(("east", "north", "comes_from"), [
    (0, -3, 0), (-3, 0, 90), (0, 3, 180), (3, 0, 270), (2, 2, 225), (-2, 2, 135), (0, 0, 0),
])
def test_wind_direction_is_where_the_wind_comes_from(monkeypatch, east, north, comes_from):
    ds = xr.Dataset({name: (("lat", "lon"), [[float(value)]]) for name, value in (("Wind_E", east), ("Wind_N", north))},
                    coords={"lat": [32.0], "lon": [-90.0]})
    assert get_wind_direction_nldas2(ds, 32.0, -90.0) == pytest.approx(comes_from)
    monkeypatch.setattr("metforce.processing.grib.get_zonal_wind_speed_grib", lambda *_: east)
    monkeypatch.setattr("metforce.processing.grib.get_meridional_wind_speed_grib", lambda *_: north)
    assert get_wind_direction([], 32.0, -90.0) == pytest.approx(comes_from)
