import colorama

COLOR = colorama.Fore.RED


def clamp(value: float) -> float:
    return min(1.0, max(0.0, value))
