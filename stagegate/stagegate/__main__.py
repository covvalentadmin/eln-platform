"""`python -m stagegate ...` = `python -m stagegate.cli ...`."""
import sys

from stagegate.cli import main

if __name__ == "__main__":
    sys.exit(main())
