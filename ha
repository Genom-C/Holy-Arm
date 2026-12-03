#!/usr/bin/env python3
"""Run the Holy Arm toolchain from a source checkout (no install needed)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from holyarm.cli import main

sys.exit(main())
