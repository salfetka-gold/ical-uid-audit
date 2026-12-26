"""Check the action's Python floor before creating its private environment."""

import sys

sys.exit(sys.version_info < (3, 11))
