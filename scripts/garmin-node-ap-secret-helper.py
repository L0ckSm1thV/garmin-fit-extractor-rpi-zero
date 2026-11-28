#!/usr/bin/env python3
"""Root-owned fixed AP secret helper entry point."""
import sys

sys.path.insert(0, "/opt/garmin-node")
from garmin_node.ap_helper import main

if __name__ == "__main__":
    raise SystemExit(main())
