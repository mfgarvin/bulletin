"""Start a GitHub Actions workflow by `workflow_dispatch`.

The Saturday processor used to start from an Actions `schedule:` cron, and
that cron is best-effort: by 2026-12-05 it fired 8h17 late, and on 2026-12-12
it fired 15h36 late (Sunday 02:13 UTC), with the freshness watcher and the
export cron also 13-15h late. A `workflow_dispatch` is not queued behind that
dispatcher - the run exists within seconds of the request - so the start time
is now owned by the home worker's cron (docker/dispatch-actions.sh), which has
fired on time every week.

Standard library only, so it runs in the worker image without the app's
dependencies and from any checkout.

Env:
  GH_DISPATCH_TOKEN  fine-grained PAT for this repo, "Actions: read and write"
  GITHUB_REPO        owner/name (default mfgarvin/bulletin)
  DISPATCH_WORKFLOW  workflow file name (default gh-actions.yml)
  DISPATCH_REF       branch (default main)

Exit 0 on a 204, 1 on any failure, 2 on misconfiguration. Never prints the
token.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com"
ATTEMPTS = 3


def dispatch(repo: str, workflow: str, ref: str, token: str,
             inputs: dict[str, str]) -> tuple[int, str]:
    body = {"ref": ref}
    if inputs:
        body["inputs"] = inputs
    req = urllib.request.Request(
        f"{API}/repos/{repo}/actions/workflows/{workflow}/dispatches",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "bulletin-worker-dispatch",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")[:300]
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return 0, str(e)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--workflow", default=os.environ.get("DISPATCH_WORKFLOW", "gh-actions.yml"))
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPO", "mfgarvin/bulletin"))
    ap.add_argument("--ref", default=os.environ.get("DISPATCH_REF", "main"))
    ap.add_argument("--input", action="append", default=[], metavar="KEY=VALUE",
                    help="workflow input (repeatable)")
    args = ap.parse_args()

    token = os.environ.get("GH_DISPATCH_TOKEN", "").strip()
    if not token:
        print("dispatch: GH_DISPATCH_TOKEN is not set - nothing dispatched", file=sys.stderr)
        return 2
    inputs = dict(kv.split("=", 1) for kv in args.input)

    target = f"{args.repo} {args.workflow} @ {args.ref}"
    for attempt in range(1, ATTEMPTS + 1):
        status, detail = dispatch(args.repo, args.workflow, args.ref, token, inputs)
        if status == 204:
            print(f"dispatch: started {target}")
            return 0
        print(f"dispatch: attempt {attempt}/{ATTEMPTS} for {target} failed: "
              f"HTTP {status or 'n/a'} {detail}", file=sys.stderr)
        # 401/403/404/422 are a bad token, missing permission or a wrong
        # name - retrying cannot fix them.
        if status in (401, 403, 404, 422):
            break
        if attempt < ATTEMPTS:
            time.sleep(30 * attempt)
    print(f"dispatch: FAILED - {target} was NOT started", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
