from koios_component_builder import ComponentLibrary

from .filters.median import MedianFilter
from .meter import MeterRegister


class AcmeTools(ComponentLibrary):
    """A library in a folder, which imports a package Koios carries and one it does not."""

    name = "acme-tools"
    major = 1
    minor = 2
    patch = 0
    description = "Filters and meter registers"
    dependencies = ["minimalmodbus>=2.1"]
    components = [MedianFilter, MeterRegister]
