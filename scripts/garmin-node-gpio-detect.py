#!/usr/bin/env python3
"""Read-only C2A probe for the uniquely named GPIO5 line.

It opens gpiochips only to inspect line metadata. It does not request GPIO lines,
write GPIO values, call NetworkManager, or start services.
"""
from __future__ import annotations

import glob
import json
import sys

LINE_NAME = "GPIO5"


def find_gpio5_line() -> tuple[str, int] | None:
    import gpiod

    matches: list[tuple[str, int]] = []
    for path in sorted(glob.glob("/dev/gpiochip*")):
        chip = None
        try:
            chip = gpiod.Chip(path)
            for offset in range(chip.get_info().num_lines):
                if chip.get_line_info(offset).name == LINE_NAME:
                    matches.append((path, offset))
        except OSError:
            continue
        finally:
            if chip is not None:
                chip.close()
    return matches[0] if len(matches) == 1 else None


def main() -> int:
    try:
        match = find_gpio5_line()
    except Exception:
        return 2
    if match is None:
        return 1
    print(json.dumps({"line_name": LINE_NAME, "chip": match[0], "offset": match[1]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
