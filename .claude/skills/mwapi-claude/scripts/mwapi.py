"""Discover MWAPI models, check quota, or send one text chat request."""

import argparse
from decimal import Decimal
from http.client import HTTPException
import json
import os
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


BASE_URL = "https://api.mwapi.dev/v1"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_api_key():
    key = os.environ.get("MWAPI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Set MWAPI_API_KEY in this process.")
    if not key.isascii() or not key.isprintable() or any(char.isspace() for char in key):
        raise RuntimeError("MWAPI API key has invalid characters.")
    return key


def call_api(route, key, body=None, *, parse_float=float):
    headers = {"Authorization": f"Bearer {key}"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")

    request = Request(f"{BASE_URL}/{route}", data=data, headers=headers)
    with build_opener(NoRedirect()).open(request, timeout=20) as response:
        result = json.load(response, parse_float=parse_float)
    return result


def read_quota(key):
    result = call_api("usage", key, parse_float=Decimal)
    if not isinstance(result, dict) or result.get("unit") != "USD":
        raise ValueError("MWAPI did not return a USD quota.")

    if "balance" in result:
        scope, amount = "баланс аккаунта", result["balance"]
    elif result.get("mode") == "quota_limited":
        scope, amount = "лимит API-ключа", result.get("remaining")
    elif isinstance(result.get("subscription"), dict):
        scope, amount = "лимит подписки", result.get("remaining")
    else:
        raise ValueError("MWAPI did not identify the quota scope.")

    if type(amount) not in (int, Decimal) or not Decimal(amount).is_finite():
        raise ValueError("MWAPI did not return a numeric USD quota.")
    if scope == "лимит подписки" and amount == -1:
        return scope, None
    return scope, Decimal(amount)


def format_quota(quota):
    scope, amount = quota
    value = "без лимита" if amount is None else f"${amount:f}"
    return f"{scope} — {value}"


def report_quota(key, stage):
    try:
        quota = read_quota(key)
    except HTTPError as exc:
        print(f"MWAPI {stage} — остаток недоступен (HTTP {exc.code})", file=sys.stderr)
    except (OSError, HTTPException, ValueError):
        print(f"MWAPI {stage} — остаток недоступен", file=sys.stderr)
    else:
        print(f"MWAPI {stage} — {format_quota(quota)}", file=sys.stderr)
        return quota
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("models", help="list model IDs")
    commands.add_parser("quota", help="show remaining MWAPI quota in USD")
    chat = commands.add_parser("chat", help="send a request read from stdin")
    chat.add_argument("--model", required=True)
    chat.add_argument("--max-tokens", type=int, default=512)
    args = parser.parse_args()

    if args.command == "chat":
        if not 1 <= args.max_tokens <= 8192:
            chat.error("--max-tokens must be in 1..8192")
        prompt = sys.stdin.read().strip()
        if not prompt:
            chat.error("provide a prompt on stdin")

    try:
        key = read_api_key()
        if args.command == "models":
            result = call_api("models", key)
            print("\n".join(sorted({model["id"] for model in result["data"]})))
        elif args.command == "quota":
            print(f"MWAPI — {format_quota(read_quota(key))}")
        else:
            before = report_quota(key, "до вызова")
            try:
                result = call_api("chat/completions", key, {
                    "model": args.model,
                    "max_tokens": args.max_tokens,
                    "messages": [{"role": "user", "content": prompt}],
                })
            finally:
                after = report_quota(key, "после вызова")
                if before and after and before[0] == after[0]:
                    if before[1] is not None and after[1] is not None:
                        change = after[1] - before[1]
                        print(f"MWAPI — изменение остатка {change:+f} USD", file=sys.stderr)
            text = result["choices"][0]["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise RuntimeError("MWAPI returned no text. Check the model and output limit.")
            print(text)
    except HTTPError as exc:
        parser.exit(1, f"MWAPI HTTP {exc.code}\n")
    except (OSError, HTTPException):
        parser.exit(1, "Could not reach MWAPI or the request timed out.\n")
    except (ValueError, KeyError, IndexError, TypeError):
        parser.exit(1, "MWAPI response could not be read.\n")
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
