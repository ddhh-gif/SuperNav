"""Explicit experiment selection for public commands."""

from __future__ import annotations

import argparse

def add_config_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", required=True, help="Complete experiment JSON path.")
