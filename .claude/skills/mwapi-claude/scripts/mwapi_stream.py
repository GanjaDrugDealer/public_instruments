"""Durable text-only Chat Completions streams. Credentials stay in the caller."""
import hashlib
import json
import os
import re
import sys
import time
from decimal import Decimal
from pathlib import Path
from tempfile import mkdtemp
from urllib.request import Request, build_opener


SECRET = re.compile(r"(?i)(bearer\s+|sk-)[A-Za-z0-9._~+/=-]{6,}")


def error_text(raw, key="", limit=300):
    """Short server explanation from an error body or stream event, without secrets."""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            pass
    if isinstance(raw, dict):
        raw = raw.get("error", raw)
    if isinstance(raw, dict):
        parts = [str(raw[name]) for name in ("type", "code", "message") if raw.get(name) not in (None, "")]
        raw = ": ".join(parts) or json.dumps(raw, ensure_ascii=False)
    text = " ".join(str(raw or "").split())
    if text.startswith("<"):
        return "ответ сервера — HTML-страница"
    if key:
        text = text.replace(key, "***")
    text = SECRET.sub(lambda match: match.group(1) + "***", text)
    return text[:limit] + ("…" if len(text) > limit else "")


def events(response):
    lines = []
    for raw in response:
        line = raw.decode("utf-8").rstrip("\r\n")
        if not line and lines:
            yield "\n".join(lines)
            lines = []
        elif line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
    if lines:
        yield "\n".join(lines)


def receive(api, key, payload, part, timeout):
    request = Request(api.BASE_URL + "/chat/completions",
                      data=json.dumps(payload, ensure_ascii=False).encode(),
                      headers={"Authorization": "Bearer " + key,
                               "Content-Type": "application/json", "Accept": "text/event-stream"})
    start = time.monotonic()
    finish = None
    chunks = 0
    with part.open("xb") as out, build_opener(api.NoRedirect()).open(request, timeout=timeout) as response:
        for data in events(response):
            if time.monotonic() - start > timeout:
                raise TimeoutError("Stream deadline reached")
            if data == "[DONE]":
                break
            event = json.loads(data)
            if "error" in event:
                detail = error_text(event["error"], key)
                raise RuntimeError("MWAPI stream error" + (f": {detail}" if detail else ""))
            for choice in event.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("tool_calls") or delta.get("refusal"):
                    raise RuntimeError("Unexpected non-text response")
                text = delta.get("content")
                if text:
                    if not isinstance(text, str) or finish:
                        raise RuntimeError("Invalid text stream")
                    out.write(text.encode())
                    out.flush()
                    os.fsync(out.fileno())
                    chunks += 1
                    if chunks == 1:
                        print(f"first text {time.monotonic()-start:.2f}s", file=sys.stderr, flush=True)
                finish = choice.get("finish_reason") or finish
    print(f"{part.name}: {chunks} chunks, finish={finish}, {time.monotonic()-start:.2f}s",
          file=sys.stderr, flush=True)
    if finish not in ("stop", "length"):
        raise RuntimeError("Stream interrupted or unsupported stop reason; check saved parts.")
    return finish


def anchor(text):
    # Repeat a verifiable suffix, including an incomplete word at the cut.
    tail = text[-120:].rstrip()
    if "\n" in tail:
        tail = "\n".join(tail.split("\n")[-3:])
    return tail.lstrip()


def join(previous, fragment):
    if not previous:
        return fragment
    overlap = anchor(previous)
    if not overlap or not fragment.lstrip().startswith(overlap):
        raise RuntimeError("Continuation did not repeat the checkpoint; review raw parts.")
    # Keep the original delimiter when the stream stopped right after it.
    suffix = fragment.lstrip()[len(overlap):]
    separator = previous[len(previous.rstrip()):]
    if separator and not suffix[:1].isspace():
        return previous + suffix
    return previous.rstrip() + suffix


def save(path, data):
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as file:
        file.write(data.encode())
        file.flush()
        os.fsync(file.fileno())
    tmp.replace(path)


def run(api, key, prompt, model, *, max_tokens=32768, continuations=3, budget="15",
        timeout=600, output_dir=None, resume=None, before_request=None):
    try:
        cap = Decimal(str(budget))
    except ArithmeticError:
        raise ValueError("Invalid budget") from None
    if not cap.is_finite() or cap <= 0 or max_tokens < 1 or continuations < 0 or timeout <= 0:
        raise ValueError("Invalid stream limits")
    if not prompt.strip():
        raise ValueError("Empty prompt")
    if resume:
        folder = Path(resume).resolve()
    else:
        root = Path(output_dir or Path.home() / ".mwapi" / "runs").resolve()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        folder = Path(mkdtemp(prefix="run-", dir=root))
    print(f"MWAPI run: {folder}", file=sys.stderr, flush=True)
    state = folder / "state.json"
    result = folder / "answer.txt"
    identity = {"model": model, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}
    if resume:
        meta = json.loads(state.read_bytes())
        if any(meta[k] != v for k, v in identity.items()):
            raise RuntimeError("Use the original prompt and model to resume.")
        if meta["status"] == "stop":
            return result.read_bytes().decode()
    before = api.report_quota(key, "до вызова")
    if not before or before[1] is None:
        raise RuntimeError("Budget cannot be checked; no request sent.")
    if not resume:
        meta = dict(identity, scope=before[0], balance=str(before[1]), parts=0, status="new")
        if before_request is not None:
            save(state, json.dumps(meta))
    if before[0] != meta["scope"]:
        raise RuntimeError("Quota scope changed.")
    answer = ""
    for n in range(1, meta["parts"] + 1):
        part = folder / f"part-{n}.txt"
        if not part.exists() and (n != meta["parts"] or meta["status"] != "incomplete"):
            raise RuntimeError("Missing checkpoint; review raw parts.")
        if part.exists() and part.stat().st_size:
            answer = join(answer, part.read_bytes().decode())
    initial = Decimal(meta["balance"])
    quota = before
    for _ in range(continuations + 1):
        if quota[1] <= 0 or initial - quota[1] >= cap:
            raise RuntimeError("Budget reached; review saved parts.")
        messages = [{"role": "user", "content": prompt}]
        if answer:
            messages.extend([{"role": "assistant", "content": answer},
                             {"role": "user", "content":
                              "Continue the original answer where it was cut off. Start by copying "
                              "this exact tail verbatim (no quotes or preamble), then complete the "
                              "answer. Preserve separators, including line breaks. Tail:\n" + anchor(answer)}])
        payload = dict(model=model, messages=messages, max_tokens=max_tokens, stream=True)
        if before_request is not None:
            before_request(payload, quota)
        meta.update(parts=meta["parts"] + 1, status="incomplete")
        part = folder / f"part-{meta['parts']}.txt"
        if part.exists():
            raise RuntimeError("Checkpoint conflict; do not resume a running job.")
        save(state, json.dumps(meta))
        try:
            finish = receive(api, key, payload, part, timeout)
        finally:
            quota = api.report_quota(key, "после вызова")
            if quota and quota[0] == before[0] and quota[1] is not None:
                print(f"MWAPI — изменение остатка {quota[1]-initial:+f} USD", file=sys.stderr)
            else:
                quota = None
        fragment = part.read_bytes().decode()
        if not fragment.strip():
            raise RuntimeError("No visible text; check the limit before resuming.")
        combined = join(answer, fragment)
        if combined.rstrip() == answer.rstrip():
            raise RuntimeError("Continuation made no progress.")
        answer = combined
        save(folder / ("answer.txt" if finish == "stop" else "partial.txt"), answer)
        meta.update(status=finish)
        save(state, json.dumps(meta))
        if quota and initial - quota[1] >= cap:
            print("MWAPI: budget threshold reached; no further calls.", file=sys.stderr)
        if finish == "stop":
            return answer
        if not quota:
            raise RuntimeError("Cannot verify budget for continuation.")
    raise RuntimeError("Continuation limit reached; resume with the original prompt.")
