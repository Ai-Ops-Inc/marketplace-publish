from koios_component_builder import ComponentLibrary

from .ratio import BlendRatio


class AcmeBlend(ComponentLibrary):
    """A library that is the whole repository, whose name is no Python name."""

    name = "acme-blend"
    major = 0
    minor = 3
    patch = 1
    description = "Blending"
    components = [BlendRatio]
