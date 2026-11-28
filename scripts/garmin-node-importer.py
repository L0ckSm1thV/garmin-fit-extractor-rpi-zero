#!/usr/bin/env python3
"""Garmin Node watch importer service entrypoint (see garmin_node.importer).

Local only: copies FIT files from the mounted watch to the SD card, drives the
yellow LED and queues local notification events. No network access.
"""
from garmin_node.importer import main


if __name__ == "__main__":
    raise SystemExit(main())
