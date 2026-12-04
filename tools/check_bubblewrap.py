#!/usr/bin/env python3
"""Run in a delegated systemd unit as the platform user; see README.md."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.sandbox_check import check_sandbox

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--exercise-limits', action='store_true', help='Additionally verify OOM termination in a 64 MiB probe cgroup')
    args = parser.parse_args()
    try:
        print(json.dumps(check_sandbox(exercise_limits=args.exercise_limits), indent=2, ensure_ascii=False))
    except Exception as error:
        print('Sandbox check failed: ' + str(error), file=sys.stderr)
        sys.exit(1)
