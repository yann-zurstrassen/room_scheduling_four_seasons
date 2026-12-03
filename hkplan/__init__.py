"""hkplan — housekeeping allocation engine.

Design principle: the engine only ever sees room numbers, room status codes,
night-of-stay counters and a numeric service level. It never accepts guest
names or free text; unknown columns or tokens are rejected at load time.
"""
__version__ = "0.1.0"
