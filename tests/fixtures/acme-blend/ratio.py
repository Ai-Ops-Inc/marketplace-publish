from koios_component_builder import (
    Component,
    ComponentCategory,
    ComponentIcon,
    Input,
    Output,
)

from .limits import clamp


class BlendRatio(Component):
    """The share of the first flow in two."""

    class Meta:
        icon = ComponentIcon.SUM
        category = ComponentCategory.MATH

    first: Input[float] = Input(default=0.0)
    second: Input[float] = Input(default=0.0)
    result: Output[float] = Output(default=0.0)

    def execute(self) -> None:
        total = self.first + self.second
        self.result = clamp(self.first / total) if total else 0.0
