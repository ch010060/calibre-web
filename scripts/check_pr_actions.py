"""Check both Regression events before merging an open PR with --match-head-commit."""
import argparse
import json
import subprocess
import sys


def api(path):
    return json.loads(subprocess.check_output(
        ["gh", "api", "repos/{owner}/{repo}/" + path], timeout=30))


def check(number, sha):
    pr = api(f"pulls/{number}")
    head = pr["head"]
    repo = pr["base"]["repo"]["id"]
    if (pr["state"] != "open" or head["sha"] != sha or
            (head["repo"] or {}).get("id") != repo):
        print("Expected an open, same-repository PR at the reviewed commit.", file=sys.stderr)
        return 1

    runs = api(f"actions/workflows/regression.yml/runs?head_sha={sha}&per_page=100")
    results = []
    for event in ("push", "pull_request"):
        # The PR event tests a merge, so a new base invalidates the old result.
        run = max((r for r in runs["workflow_runs"]
                   if r["event"] == event and r["head_sha"] == sha and r["head_branch"] == head["ref"]
                   and (r["head_repository"] or {}).get("id") == repo
                   and (event == "push" or any(
                       p["number"] == number and p["base"]["sha"] == pr["base"]["sha"]
                       for p in r["pull_requests"]))),
                  key=lambda r: r["run_number"], default=None)
        if not run:
            print(event, "missing for the current revisions")
            results.append(3)
        else:
            print(event, run["status"], run["conclusion"], run["html_url"])
            if run["status"] != "completed":
                results.append(2)
            elif run["conclusion"] != "success":
                results.append(1)
    return min(results, default=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, epilog="1 blocked, 2 pending, 3 missing")
    parser.add_argument("number", type=int)
    parser.add_argument("sha", help="Full reviewed head SHA")
    args = parser.parse_args()
    try:
        sys.exit(check(args.number, args.sha))
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError) as error:
        sys.exit(f"Could not verify GitHub Actions: {error}")
