"""Locks shared by every install that uses the same database (team mode).

In team mode several computers run Orvel against one Postgres database. Work
that must happen once per business, not once per computer (migrations, daily
jobs, automatic backups), takes a Postgres advisory lock first:

    with dblock.held("daily") as got:
        if got:
            ...  # only one install at a time gets here

Advisory locks belong to the database session, so they're released when the
block ends or when the computer holding one drops off (its connection closes).
They need a direct connection: a pooler in transaction mode (Neon's "-pooler"
host) hands each statement to a different session and the lock means nothing.

On SQLite (one computer) there is nobody to share with: `held` always gets the
lock at once and does nothing in the database.
"""

import contextlib
import time
import zlib

from django.db import connection as default_connection

# The first half of every Orvel lock key ("ORVL"), so other software using
# advisory locks in the same database doesn't collide with ours.
NAMESPACE = 0x4F52564C


def shared(connection=None) -> bool:
    """True when the database can be shared by several installs (Postgres)."""
    return (connection or default_connection).vendor == "postgresql"


def key(name: str) -> tuple[int, int]:
    """The (namespace, id) pair Postgres uses for the lock called `name`."""
    number = zlib.crc32(name.encode())
    return NAMESPACE, number - 2**32 if number >= 2**31 else number


@contextlib.contextmanager
def held(name: str, *, wait: bool = False, timeout: float | None = None, connection=None):
    """Hold the lock `name` for the block; yields whether it was got.

    wait=False: try once (another install has it → False).
    wait=True: wait for it, up to `timeout` seconds if given (then False).
    """
    connection = connection or default_connection
    if not shared(connection):
        yield True
        return
    got = _acquire(connection, key(name), wait=wait, timeout=timeout)
    try:
        yield got
    finally:
        if got:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s::int4, %s::int4)", key(name))


def _acquire(connection, pair, *, wait, timeout) -> bool:
    deadline = None if timeout is None else time.monotonic() + timeout
    with connection.cursor() as cursor:
        if wait and deadline is None:
            cursor.execute("SELECT pg_advisory_lock(%s::int4, %s::int4)", pair)
            return True
        while True:
            cursor.execute("SELECT pg_try_advisory_lock(%s::int4, %s::int4)", pair)
            if cursor.fetchone()[0]:
                return True
            if not wait or time.monotonic() >= deadline:
                return False
            time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
