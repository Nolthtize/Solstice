"""PyInstaller entry: real JSONL backend, no GUI or development interpreter."""
from builder.backend.bridge import main

if __name__ == "__main__":
    raise SystemExit(main())
