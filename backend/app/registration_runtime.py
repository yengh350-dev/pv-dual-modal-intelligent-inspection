"""Keep native image libraries out of the operations API startup path."""
VERSION = "image-registration-1.3"


def register_pair(rgb_bytes, thermal_bytes, options=None, **kwargs):
    from .image_registration import register_pair as run
    return run(rgb_bytes, thermal_bytes, options, **kwargs)


def learned_identity():
    from .learned_registration import learned_identity as read_identity
    return read_identity()

