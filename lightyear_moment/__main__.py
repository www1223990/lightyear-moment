"""Allow ``python -m lightyear_moment`` (legacy: ``python -m pulsar_entropy``)."""
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())