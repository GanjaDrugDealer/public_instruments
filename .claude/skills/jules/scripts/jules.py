"""Inspect Jules sessions or start one draft task after explicit authorization."""
import argparse
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

BASE = "https://jules.googleapis.com/v1alpha/"
SESSION = re.compile(r"[A-Za-z0-9_-]{1,120}")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,119}")
BRIEF_LIMIT = 128 * 1024
RESPONSE_LIMIT = 8 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call(path, body=None):
    key = os.environ.get("JULES_API_KEY", "").strip()
    if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise ValueError("Set a valid JULES_API_KEY in this process.")
    headers = {"X-Goog-Api-Key": key, "Content-Type": "application/json"}
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = Request(BASE + path, data=data, headers=headers)
    with build_opener(NoRedirect()).open(request, timeout=30) as resp:
        raw = resp.read(RESPONSE_LIMIT + 1)
    if len(raw) > RESPONSE_LIMIT:
        raise ValueError("Jules returned an oversized response.")
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError("Unexpected Jules response.")
    return payload


def session_id(value):
    value = value.removeprefix("sessions/")
    if not SESSION.fullmatch(value):
        raise argparse.ArgumentTypeError("Use a Jules session ID, not a URL.")
    return value


def new_session(repo, branch, brief):
    if not REPO.fullmatch(repo) or not BRANCH.fullmatch(branch) or ".." in branch:
        raise ValueError("Use a repository in owner/name form and an explicit branch.")
    if not brief.strip():
        raise ValueError("The brief must contain text.")
    return call("sessions", {
        "prompt": brief,
        "sourceContext": {
            "source": f"sources/github/{repo}",
            "githubRepoContext": {"startingBranch": branch},
        },
        "requirePlanApproval": True,
    })


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "patch"):
        sub = commands.add_parser(action)
        sub.add_argument("session", type=session_id)
        if action == "patch":
            sub.add_argument("output", type=Path)
    start = commands.add_parser("new")
    start.add_argument("repo")
    start.add_argument("--branch", required=True)
    start.add_argument("--confirm-cloud", action="store_true", required=True,
                       help="explicitly authorize transfer of this brief to Jules")
    start.add_argument("brief", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "new":
            with args.brief.open("rb") as file:
                raw = file.read(BRIEF_LIMIT + 1)
            if len(raw) > BRIEF_LIMIT:
                raise ValueError("The brief exceeds the input limit.")
            result = new_session(args.repo, args.branch, raw.decode("utf-8"))
            print(json.dumps({key: result.get(key) for key in ("id", "state")}))
            return 0
        result = call("sessions/" + args.session)
        if args.action == "status":
            print(json.dumps({key: result.get(key) for key in ("state", "updateTime")}))
            return 0
        patch = next((item.get("changeSet", {}).get("gitPatch", {}).get("unidiffPatch")
                      for item in result.get("outputs", []) if "changeSet" in item), None)
        if not isinstance(patch, str) or not patch.strip():
            raise ValueError("Jules did not return a diff.")
        with args.output.open("x", encoding="utf-8", newline="\n") as file:
            file.write(patch)
        print("Saved the diff to a new file without applying it.")
    except HTTPError as error:
        print(f"Jules HTTP {error.code}; response body suppressed.", file=sys.stderr)
        return 1
    except (OSError, URLError, ValueError, UnicodeError, KeyError, TypeError):
        print("Jules command failed. Check access, input, and that the output path is new.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
