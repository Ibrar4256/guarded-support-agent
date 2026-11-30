"""``python -m agent.api``: the production chat API (ADR-031)."""

import os
import sys

from agent.api.main import main

if __name__ == "__main__":
    sys.exit(main(os.environ))
