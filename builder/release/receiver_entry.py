"""Frozen receiver transport; the native shell owns consent and window lifetime."""
from builder.executor.receiver import main


if __name__ == "__main__":
    raise SystemExit(main())
