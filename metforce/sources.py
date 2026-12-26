"""
The data sources. Before you add one, read docs/What_Each_Row_Means.md: a row belongs to its time, and every source
has to give its values for that time.
"""
from abc import ABC
from enum import Enum
from typing import Callable

from metforce.data_types import Parameters
from metforce.processing.hrrr import process_hrrr_data
from metforce.processing.nldas2 import process_nldas2_data
from metforce.processing.metstation import process_metstation_data
from metforce.processing.pv import process_pvlib_data
from metforce.processing.derived_data import process_global_data
from metforce.processing.derived_data import process_brunt_data


class DataSourceStrategy(ABC):
    def __init__(self, processing_function: Callable):
        self.processing_function = processing_function

    def process_data(self, parameters: Parameters, **kwargs):
        return self.processing_function(parameters, **kwargs)


class HRRRDataSourceStrategy(DataSourceStrategy):

    def __init__(self):
        super().__init__(process_hrrr_data)


class NLDAS2DataSourceStrategy(DataSourceStrategy):

    def __init__(self):
        super().__init__(process_nldas2_data)


class MetDataSourceStrategy(DataSourceStrategy):

    def __init__(self):
        super().__init__(process_metstation_data)


class PvlibDataSourceStrategy(DataSourceStrategy):
    def __init__(self):
        super().__init__(process_pvlib_data)


class GlobalDataSourceStrategy(DataSourceStrategy):
    def __init__(self):
        super().__init__(process_global_data)

class BruntDataSourceStrategy(DataSourceStrategy):
    def __init__(self):
        super().__init__(process_brunt_data)


class Source(Enum):
    HRRR = "hrrr"
    NLDAS2 = "nldas2"
    MET = "met"
    PVLIB = "pvlib"
    GLOBAL = "global"
    BRUNT = "brunt"


def check_sources(parameters: Parameters, *, station: bool, pull_nldas2: bool) -> None:
    """Stop before any download when a source is not available or the sunlight split is not clear."""
    def users(source: str) -> str:
        return ", ".join(name for name, settings in parameters.items() if settings["source"] == source)

    if users("nldas2") and not pull_nldas2:
        raise ValueError(f'These parameters have source = "nldas2", but pull_nldas2 is false: {users("nldas2")}. '
                         "Set pull_nldas2 = true under [optional], or give them another source.")
    if users("met") and not station:
        raise ValueError(f'These parameters have source = "met", but there is no station file: {users("met")}. '
                         "Set metfile under [optional], or give them another source. "
                         'A weather parameter that is missing under [parameters] also gets source = "met".')
    direct, diffuse = (parameters.get(name, {}).get("source", "met") for name in ("direct_shortwave", "diffuse_shortwave"))
    kinds = {"a fixed share" if source == "global_fraction" or source.endswith("%") else source.lower() for source in (direct, diffuse)}
    if len(kinds) > 1 and "met" not in kinds:
        raise ValueError(f'direct_shortwave has source = "{direct}" and diffuse_shortwave has source = "{diffuse}". '
                         "One calculation gives both parts. Give both the same source, or both a fixed share, "
                         'such as "global_80%" for direct_shortwave and "global_20%" for diffuse_shortwave.')


source_strategies = {
    # First, so that a site or date without HRRR stops before the longer downloads.
    Source.HRRR.value: HRRRDataSourceStrategy(),
    Source.NLDAS2.value: NLDAS2DataSourceStrategy(),
    Source.MET.value: MetDataSourceStrategy(),
    Source.PVLIB.value: PvlibDataSourceStrategy(),
    Source.GLOBAL.value: GlobalDataSourceStrategy(),
    Source.BRUNT.value: BruntDataSourceStrategy()
}
