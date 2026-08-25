"""Deterministic RNG derivation.

Every source of randomness in a run derives from (seed, *key) via SHA-256, so
world transitions are a pure function of (genesis, action stream, seed) and any
subsystem can mint an independent stream without coordination.
"""
from __future__ import annotations

from hashlib import sha256
import random


def derive_rng(seed: int, *key: object) -> random.Random:
    material = "|".join([str(seed), *(str(part) for part in key)]).encode()
    return random.Random(int.from_bytes(sha256(material).digest()[:8], "big"))
