"""Run one Locust profile headless and print the summary.

Profiles:
  scenario  the ticket's own profile: 300 scans spread over the 15 minutes
            before the doors open (rising arrival density);
  burst     300 scans in 60 seconds (opening-minute crush / headroom check).

Both need a seeded plan: python scripts/seed_event.py
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = REPO_ROOT / "evidence"

PROFILES = {
    "scenario": {
        "plan": "locust/plan-scenario.json",
        "window_seconds": 900,
        "users": 40,
        "arrival": "ramp",
        "run_time_seconds": 1020,
    },
    "burst": {
        "plan": "locust/plan-burst.json",
        "window_seconds": 60,
        "users": 60,
        "arrival": "uniform",
        "run_time_seconds": 180,
    },
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", choices=sorted(PROFILES))
    parser.add_argument("--host", default=os.environ.get("CHECKIN_HOST", "http://127.0.0.1:8801"))
    parser.add_argument("--tag", default=None, help="evidence file suffix (default: profile name)")
    args = parser.parse_args()

    profile = PROFILES[args.profile]
    tag = args.tag or args.profile
    csv_prefix = EVIDENCE / f"locust-{tag}"
    EVIDENCE.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    # Local loopback load only: a corporate/system proxy in the shell must not
    # be used for 127.0.0.1 traffic (and malformed NO_PROXY entries make
    # requests/httpx fail before the first request).
    for proxy_var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env[proxy_var] = ""
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    env.update(
        {
            "PYTHONUTF8": "1",
            "CHECKIN_PLAN": str(REPO_ROOT / profile["plan"]),
            "CHECKIN_WINDOW_SECONDS": str(profile["window_seconds"]),
            "CHECKIN_ARRIVAL": profile["arrival"],
            "CHECKIN_USERS": str(profile["users"]),
            "CHECKIN_REQUESTS_JSONL": str(EVIDENCE / f"locust-requests-{tag}.jsonl"),
        }
    )

    cmd = [
        sys.executable,
        "-m",
        "locust",
        "-f",
        str(REPO_ROOT / "locust" / "locustfile.py"),
        "--headless",
        "--only-summary",
        "--host",
        args.host,
        "--users",
        str(profile["users"]),
        "--spawn-rate",
        str(profile["users"]),
        "--run-time",
        f"{profile['run_time_seconds']}s",
        "--csv",
        str(csv_prefix),
        "--html",
        str(EVIDENCE / f"locust-{tag}.html"),
        "--loglevel",
        "WARNING",
        "--print-stats",
    ]
    print(" ".join(cmd))
    completed = subprocess.run(cmd, env=env, check=False)
    print(f"locust process exit code: {completed.returncode}")

    # The run's verdict comes from the statistics (all planned scans executed,
    # zero failures), not from locust's own exit code: locust also returns
    # non-zero when a scripted run is stopped by the load script itself.
    summary = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "summarize_locust.py"),
            tag,
            "--locust-exit-code",
            str(completed.returncode),
        ],
        env=env,
        check=False,
    )
    return summary.returncode


if __name__ == "__main__":
    raise SystemExit(main())
