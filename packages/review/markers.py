"""Number-dependent marker geometry shared by the screen and both PDF layouts."""

PIN_RADIUS_PT = 9
LARGE_RADIUS_PT = 10.25
INK = (18, 47, 72)


def pin_radius_pt(number: int) -> float:
    # Cap the diameter even on unusually long manuscripts. Further digits
    # fit by width, without pushing the circle into the comment text.
    return LARGE_RADIUS_PT if number >= 100 else PIN_RADIUS_PT


def digit_scale(number: int) -> float:
    """Preferred em size relative to diameter, before measuring the ink."""
    return 0.62 if number < 10 else 0.54 if number < 100 else 0.42
