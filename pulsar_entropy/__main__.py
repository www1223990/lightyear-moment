"""Allow legacy ``python -m pulsar_entropy`` (forwards to lightyear_moment)."""
from lightyear_moment.cli import main

if __name__ == "__main__":
    raise SystemExit(main())