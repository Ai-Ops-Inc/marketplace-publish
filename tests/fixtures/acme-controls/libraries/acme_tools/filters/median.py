from koios_component_builder import (
    Component,
    ComponentCategory,
    ComponentIcon,
    Input,
    Output,
)
from scipy.ndimage import median_filter

from ..units import to_kelvin


class MedianFilter(Component):
    """The median of three temperatures, in kelvin."""

    class Meta:
        icon = ComponentIcon.SUM
        category = ComponentCategory.MATH

    first: Input[float] = Input(default=0.0)
    second: Input[float] = Input(default=0.0)
    third: Input[float] = Input(default=0.0)
    result: Output[float] = Output(default=0.0)

    def execute(self) -> None:
        values = [self.first, self.second, self.third]
        self.result = to_kelvin(float(median_filter(values, size=3)[1]))
