"""Named, independent random streams.

Every resource, truck and generator step draws from its own stream derived from
(seed, name). Changing one decision in a scenario therefore does not shift the
random draws of unrelated processes (common random numbers).
"""

import zlib

import numpy as np


def stream(seed: int, name: str) -> np.random.Generator:
    """Return a reproducible generator for one named consumer of randomness."""
    return np.random.default_rng([seed, zlib.crc32(name.encode())])
