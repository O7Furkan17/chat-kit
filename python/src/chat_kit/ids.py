"""Mints every wire id the server writes (CONTRACT.md §2.3, §2.9)."""

import secrets
import uuid
from typing import Final

from chat_kit.clock import Clock

_COUNTER_MAX: Final = 0xFFF


class Uuid7Ids:
    """Mints UUIDv7 ids, each greater than the one this instance minted before.

    The 12 bits after the timestamp are a counter (RFC 9562 §6.2, method 1).
    It starts at a random value below 2048 on each new millisecond and counts
    up within one. When the clock stands still or goes back, the id keeps the
    last millisecond and the counter counts on; when the counter is full, the
    id borrows the next millisecond. Ids therefore never decrease, and the
    later of two conversations this process creates in one millisecond has
    the greater id, which breaks a tie for the current conversation (§7.2),
    as long as the process mints every id from one instance.

    Ids are minted on one event loop; an instance is not thread-safe.

    Args:
        clock: The clock that stamps each id.
    """

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._last_ms = -1
        self._counter = 0

    def __call__(self) -> str:
        """Mint an id.

        Returns:
            A UUIDv7 in its canonical lowercase form.
        """
        now = self._clock.now_ms()
        if now > self._last_ms:
            self._last_ms, self._counter = now, secrets.randbits(11)
        elif self._counter < _COUNTER_MAX:
            self._counter += 1
        else:
            self._last_ms, self._counter = self._last_ms + 1, secrets.randbits(11)
        value = (
            self._last_ms << 80
            | 0x7 << 76
            | self._counter << 64
            | 0b10 << 62
            | secrets.randbits(62)
        )
        return str(uuid.UUID(int=value))
