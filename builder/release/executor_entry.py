"""Frozen core CLI entry; execution remains explicit through signed packages."""
from builder.executor.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
