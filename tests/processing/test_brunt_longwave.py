"""downwelling_lwir from Brunt's clear-sky formula."""
import numpy as np
import pandas as pd
import pytest

from metforce.processing.derived_data import calculate_dlr_brunt


def brunt(celsius, humidity):
    return calculate_dlr_brunt(pd.Series(celsius, dtype=float), pd.Series(humidity, dtype=float)).to_numpy()


def test_known_values():
    """By hand: e = 4.36 and 11.83 hPa, so the sky emits 0.7349 and 0.8106 of a black body."""
    assert brunt([5, 20], [50, 50]) == pytest.approx([249.4, 339.4], abs=0.3)
    assert brunt([30], [100]) == pytest.approx([472.9], abs=0.3)


def test_dry_air_leaves_the_constant_term():
    assert brunt([20], [0]) == pytest.approx([0.618 * 5.67e-8 * 293.15**4])


def test_very_humid_air_emits_as_a_black_body():
    assert brunt([40], [100]) == pytest.approx([5.67e-8 * 313.15**4])


def test_the_sky_never_emits_more_than_a_black_body():
    celsius, humidity = (grid.ravel() for grid in np.meshgrid(np.arange(-40, 41, 5), np.arange(0, 101, 10)))
    assert (brunt(celsius, humidity) <= 5.67e-8 * (celsius + 273.15) ** 4).all()
