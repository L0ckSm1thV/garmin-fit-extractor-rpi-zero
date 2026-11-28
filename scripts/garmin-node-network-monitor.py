#!/usr/bin/env python3
"""Garmin Node network monitor + red LED entrypoint (see garmin_node.netmon).

Observes the hotspot / AP state and internet reachability; never changes the
network.
"""
from garmin_node.netmon import main


if __name__ == "__main__":
    raise SystemExit(main())
