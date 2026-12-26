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


source_strategies = {
    # First, so that a site or date without HRRR stops before the longer downloads.
    Source.HRRR.value: HRRRDataSourceStrategy(),
    Source.NLDAS2.value: NLDAS2DataSourceStrategy(),
    Source.MET.value: MetDataSourceStrategy(),
    Source.PVLIB.value: PvlibDataSourceStrategy(),
    Source.GLOBAL.value: GlobalDataSourceStrategy(),
    Source.BRUNT.value: BruntDataSourceStrategy()
}
