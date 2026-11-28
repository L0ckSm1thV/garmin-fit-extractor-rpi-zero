#!/usr/bin/env python3
"""Root-owned fixed Wi-Fi profile helper entry point."""
import sys

sys.path.insert(0, "/opt/garmin-node")
from garmin_node.wifi_helper import main

if __name__ == "__main__":
    raise SystemExit(main())
