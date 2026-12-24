"""Model access behind one stateless call: complete(system, prompt) -> Completion.

Two backends, picked by DESK_BACKEND or by what is installed:

  api  the official Anthropic SDK (pip install anthropic, then `ant auth login`
       or ANTHROPIC_API_KEY)
  cli  the Claude Code command line in headless mode (`claude -p`), with every
       tool, setting and MCP server switched off so it is a bare model call

A model name that starts with "codex" goes to the OpenAI Codex command line
(`codex exec`, read only sandbox, empty folder) whatever the backend, which is
how the reviewer experiment gets a second model family. "codex" alone uses that
tool's configured default model, "codex:<name>" names one. Set DESK_CODEX_HOME
to a folder holding only your Codex sign-in so that your own instruction files
(AGENTS.md and the like) do not reach the reviewer.

Every call is appended to a JSONL ledger when one is given, so a run can be
audited and priced afterwards. Nothing here knows about the agent.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import asdict, dataclass

MODELS = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-6",
    "opus": "claude-opus-5-6",
}

# USD per million tokens (input, output), list prices on 2026-12-24.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-sonnet-5-6": (2.00, 10.00),
    "claude-opus-5-6": (4.00, 20.00),
}


class ModelError(RuntimeError):
    """The backend failed after retries. The agent turns this into an abstention."""


@dataclass
class Completion:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    seconds: float
    backend: str

    @property
    def cost_usd(self) -> float:
        return price(self.model, self.input_tokens, self.output_tokens)


def price(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES.get(model, (0.0, 0.0))
    return (input_tokens * pin + output_tokens * pout) / 1_000_000


def resolve(model: str) -> str:
    return MODELS.get(model, model)


def pick_backend() -> str:
    forced = os.environ.get("DESK_BACKEND")
    if forced:
        return forced
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "api"
    if shutil.which("claude"):
        return "cli"
    return "api"


def _call_cli(system: str, prompt: str, model: str, timeout: float) -> Completion:
    start = time.monotonic()
    proc = subprocess.run(
        ["claude", "-p", "--model", model, "--system-prompt", system,
         "--tools", "", "--strict-mcp-config", "--setting-sources", "",
         "--output-format", "json"],
        input=prompt, capture_output=True, text=True, timeout=timeout,
    )
    if proc.returncode != 0:
        raise ModelError(f"claude exited {proc.returncode}: {proc.stderr[:300]}")
    out = json.loads(proc.stdout)
    if out.get("is_error"):
        raise ModelError(str(out.get("result"))[:300])
    usage = out.get("usage", {})
    tokens_in = sum(int(usage.get(k) or 0) for k in (
        "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    return Completion(out.get("result") or "", model, tokens_in,
                      int(usage.get("output_tokens") or 0),
                      time.monotonic() - start, "cli")


def _call_codex(system: str, prompt: str, model: str, timeout: float) -> Completion:
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as empty:
        last = os.path.join(empty, "last.txt")
        cmd = ["codex", "exec", "--skip-git-repo-check", "--ephemeral",
               "-s", "read-only", "-C", empty, "-o", last, "--json"]
        if ":" in model:
            cmd += ["-m", model.split(":", 1)[1]]
        env = dict(os.environ)
        if os.environ.get("DESK_CODEX_HOME"):
            env["CODEX_HOME"] = os.environ["DESK_CODEX_HOME"]
        proc = subprocess.run(cmd + ["-"], input=f"{system}\n\n{prompt}", env=env,
                              capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0 or not os.path.exists(last):
            raise ModelError(f"codex exited {proc.returncode}: {proc.stderr[:300]}")
        with open(last) as handle:
            text = handle.read()
    tokens_in = tokens_out = 0
    for line in proc.stdout.splitlines():
        try:
            usage = json.loads(line).get("usage")
        except (json.JSONDecodeError, AttributeError):
            continue
        if usage:
            tokens_in += int(usage.get("input_tokens") or 0)
            tokens_out += int(usage.get("output_tokens") or 0)
    return Completion(text, model, tokens_in, tokens_out,
                      time.monotonic() - start, "codex")


_client = None
_client_lock = threading.Lock()


def _call_api(system: str, prompt: str, model: str, timeout: float,
              max_tokens: int) -> Completion:
    global _client
    import anthropic  # imported here so the cli backend needs no install

    with _client_lock:
        if _client is None:
            _client = anthropic.Anthropic()
    start = time.monotonic()
    try:
        response = _client.with_options(timeout=timeout).messages.create(
            model=model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.APIStatusError as err:
        raise ModelError(f"api status {err.status_code}: {str(err)[:200]}") from err
    except anthropic.APIConnectionError as err:
        raise ModelError("api connection failed") from err
    if response.stop_reason == "refusal":
        raise ModelError("model declined the request")
    text = "".join(b.text for b in response.content if b.type == "text")
    usage = response.usage
    tokens_in = (usage.input_tokens + (usage.cache_creation_input_tokens or 0)
                 + (usage.cache_read_input_tokens or 0))
    return Completion(text, model, tokens_in, usage.output_tokens,
                      time.monotonic() - start, "api")


_ledger_lock = threading.Lock()


def complete(system: str, prompt: str, model: str = "haiku", *,
             timeout: float = 120.0, max_tokens: int = 4000, retries: int = 2,
             ledger: str | None = None, tag: str = "") -> Completion:
    """One model call. Retries transient failures, then raises ModelError."""
    model = resolve(model)
    backend = pick_backend()
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            if model.startswith("codex"):
                done = _call_codex(system, prompt, model, timeout)
            elif backend == "cli":
                done = _call_cli(system, prompt, model, timeout)
            else:
                done = _call_api(system, prompt, model, timeout, max_tokens)
            break
        except (ModelError, subprocess.TimeoutExpired, json.JSONDecodeError) as err:
            last = err
            time.sleep(2 * (attempt + 1))
    else:
        raise ModelError(f"{backend} backend failed: {last}")
    if ledger:
        row = asdict(done) | {"tag": tag, "cost_usd": done.cost_usd,
                              "prompt_chars": len(system) + len(prompt)}
        row.pop("text")
        with _ledger_lock, open(ledger, "a") as handle:
            handle.write(json.dumps(row) + "\n")
    return done
