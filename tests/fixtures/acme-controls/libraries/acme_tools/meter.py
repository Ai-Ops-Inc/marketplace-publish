import minimalmodbus
from koios_component_builder import (
    Component,
    ComponentCategory,
    ComponentIcon,
    Input,
    Output,
)


class MeterRegister(Component):
    """A meter's two registers as one number."""

    class Meta:
        icon = ComponentIcon.SUM
        category = ComponentCategory.MATH

    high: Input[float] = Input(default=0.0)
    low: Input[float] = Input(default=0.0)
    result: Output[float] = Output(default=0.0)

    def execute(self) -> None:
        order = minimalmodbus.BYTEORDER_BIG
        self.result = (self.high * 65536 + self.low) if order == 0 else self.low
