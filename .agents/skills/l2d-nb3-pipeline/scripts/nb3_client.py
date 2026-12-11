#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""
Generic OpenAI-compatible streaming SSE image generation client for nano-banana-3 (and similar models).

Features:
- Streaming SSE (`stream: true`) via curl to avoid Cloudflare / reverse-proxy 524 timeouts.
- Zero hardcoded credentials or endpoints (configured via env vars or CLI flags).
- Supports both single-job and bounded-concurrency batch JSON execution with retry/backoff.
- Handles base64 data URIs (Markdown or raw) and remote image URLs returned in SSE chunks.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

DATA_URI_RE = re.compile(r"data:image/([a-zA-Z0-9+.-]+);base64,([A-Za-z0-9+/=\s]+)")
MD_URL_RE = re.compile(r"!\[[^\]]*\]\((https?://[^)\s]+)\)")


def guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    if ext == ".gif":
        return "image/gif"
    return "image/jpeg"


def call_nb3(
    prompt: str,
    ref_paths: list[str],
    out_path: str | Path,
    *,
    api_key: str,
    base_url: str,
    model: str,
    timeout_sec: int = 240,
    retries: int = 3,
    retry_delay: float = 3.0,
    skip_existing: bool = False,
    dry_run: bool = False,
) -> Path:
    out = Path(out_path)
    if skip_existing and out.exists() and out.stat().st_size > 0:
        print(f"[SKIP] {out} already exists ({out.stat().st_size} bytes)", flush=True)
        return out

    for rp in ref_paths:
        if not Path(rp).is_file():
            raise FileNotFoundError(f"Reference image not found: {rp}")

    url = f"{base_url.rstrip('/')}/v1/chat/completions"
    if dry_run:
        print(f"[DRY-RUN] POST {url} model={model} refs={len(ref_paths)} -> {out}", flush=True)
        return out

    if not api_key:
        raise RuntimeError("API key is required. Set NB3_API_KEY or pass --api-key.")

    content: list[dict] = []
    for rp in ref_paths:
        p = Path(rp)
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        content.append({"type": "image_url", "image_url": {"url": f"data:{guess_mime(p)};base64,{b64}"}})
    content.append({"type": "text", "text": prompt})

    payload = {
        "model": model,
        "stream": True,
        "messages": [{"role": "user", "content": content}],
    }

    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as tf:
        json.dump(payload, tf, ensure_ascii=False)
        payload_file = tf.name

    try:
        cmd = [
            "curl", "-sS", "-N",
            "--max-time", str(timeout_sec),
            "-X", "POST", url,
            "-H", "Content-Type: application/json",
            "-H", f"Authorization: Bearer {api_key}",
            "--data-binary", f"@{payload_file}",
        ]
        last_err = ""
        raw = ""
        for attempt in range(1, retries + 1):
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and res.stdout.strip():
                raw = res.stdout
                break
            last_err = f"attempt {attempt}/{retries} failed (rc={res.returncode}): {res.stderr.strip()[:300]}"
            print(f"[WARN] {out.name}: {last_err}", file=sys.stderr, flush=True)
            if attempt < retries:
                time.sleep(retry_delay * attempt)
        else:
            raise RuntimeError(f"Request failed after {retries} attempts: {last_err}")
    finally:
        try:
            os.unlink(payload_file)
        except OSError:
            pass

    # Parse SSE deltas (also gracefully handle non-streaming JSON fallback)
    chunks: list[str] = []
    stripped = raw.lstrip()
    if stripped.startswith("{"):
        j = json.loads(stripped)
        if "error" in j:
            raise RuntimeError(f"API error: {json.dumps(j['error'], ensure_ascii=False)[:500]}")
        for c in j.get("choices", []):
            msg = c.get("message", {})
            if isinstance(msg.get("content"), str):
                chunks.append(msg["content"])
    else:
        for line in raw.splitlines():
            if not line.startswith("data:"):
                continue
            s = line[5:].strip()
            if not s or s == "[DONE]":
                continue
            try:
                j = json.loads(s)
            except json.JSONDecodeError:
                continue
            if "error" in j:
                raise RuntimeError(f"API error: {json.dumps(j['error'], ensure_ascii=False)[:500]}")
            for c in j.get("choices", []):
                delta = c.get("delta", {})
                if isinstance(delta.get("content"), str):
                    chunks.append(delta["content"])

    full = "".join(chunks)
    m = DATA_URI_RE.search(full)
    if m:
        fmt = m.group(1)
        img_bytes = base64.b64decode(re.sub(r"\s+", "", m.group(2)))
    else:
        u = MD_URL_RE.search(full)
        if not u:
            raise RuntimeError(
                f"No image data URI or URL found in response for {out.name} "
                f"(len={len(full)}, head={full[:300]!r}, raw_head={raw[:300]!r})"
            )
        img_url = u.group(1)
        with urllib.request.urlopen(img_url, timeout=60) as resp:
            img_bytes = resp.read()
            fmt = resp.headers.get_content_subtype() or "png"

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(img_bytes)
    print(f"[SAVED] {out} (image/{fmt}, {len(img_bytes):,} bytes)", flush=True)
    return out


def cmd_single(args: argparse.Namespace) -> int:
    prompt = args.prompt
    if args.prompt_file:
        prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    if not prompt:
        raise SystemExit("Provide either --prompt or --prompt-file.")

    call_nb3(
        prompt=prompt,
        ref_paths=args.ref or [],
        out_path=args.out,
        api_key=args.api_key,
        base_url=args.base_url,
        model=args.model,
        timeout_sec=args.timeout,
        retries=args.retries,
        skip_existing=args.skip_existing,
        dry_run=args.dry_run,
    )
    return 0


def cmd_batch(args: argparse.Namespace) -> int:
    jobs_path = Path(args.jobs)
    jobs = json.loads(jobs_path.read_text(encoding="utf-8"))
    if not isinstance(jobs, list) or not jobs:
        raise SystemExit("Jobs JSON must be a non-empty list of objects.")

    workers = max(1, min(args.workers, 6))
    print(f"=== Running {len(jobs)} job(s) with workers={workers}, model={args.model} ===", flush=True)

    failed: list[tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {}
        for idx, job in enumerate(jobs):
            jid = job.get("id") or Path(job["out"]).stem
            prompt = job.get("prompt")
            if not prompt and job.get("prompt_file"):
                prompt = Path(job["prompt_file"]).read_text(encoding="utf-8")
            if not prompt:
                raise ValueError(f"Job {jid!r} missing 'prompt' or 'prompt_file'")
            refs = job.get("refs", [])
            if args.delay > 0 and idx > 0 and idx < workers:
                time.sleep(args.delay)
            fut = ex.submit(
                call_nb3,
                prompt=prompt,
                ref_paths=refs,
                out_path=job["out"],
                api_key=args.api_key,
                base_url=job.get("base_url") or args.base_url,
                model=job.get("model") or args.model,
                timeout_sec=int(job.get("timeout", args.timeout)),
                retries=int(job.get("retries", args.retries)),
                skip_existing=args.skip_existing,
                dry_run=args.dry_run,
            )
            futs[fut] = jid

        for fut in as_completed(futs):
            jid = futs[fut]
            try:
                fut.result()
                print(f"[OK] {jid}", flush=True)
            except Exception as e:
                print(f"[FAIL] {jid}: {e}", file=sys.stderr, flush=True)
                failed.append((jid, str(e)))

    if failed:
        print(f"Batch finished with {len(failed)} failure(s): {[f[0] for f in failed]}", file=sys.stderr)
        return 1
    print(f"=== All {len(jobs)} job(s) succeeded ===", flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Generic streaming SSE image-generation client for nano-banana-3."
    )
    p.add_argument("--api-key", default=os.environ.get("NB3_API_KEY", "").strip(), help="API key (default: $NB3_API_KEY)")
    p.add_argument("--base-url", default=os.environ.get("NB3_BASE_URL", "https://api.openai.com").strip(), help="API base URL (default: $NB3_BASE_URL)")
    p.add_argument("--model", default=os.environ.get("NB3_MODEL", "nano-banana-3").strip(), help="Model name (default: $NB3_MODEL or nano-banana-3)")
    p.add_argument("--timeout", type=int, default=240, help="Per-request timeout in seconds (default: 240)")
    p.add_argument("--retries", type=int, default=3, help="Retry attempts per job (default: 3)")
    p.add_argument("--skip-existing", action="store_true", help="Skip output files that already exist and are non-empty")
    p.add_argument("--dry-run", action="store_true", help="Validate inputs and print planned requests without calling the API")

    sub = p.add_subparsers(dest="command", required=True)

    sp_single = sub.add_parser("single", help="Generate a single image")
    sp_single.add_argument("--out", required=True, help="Output image path")
    sp_single.add_argument("--prompt", help="Inline prompt text")
    sp_single.add_argument("--prompt-file", help="Path to UTF-8 text file containing prompt")
    sp_single.add_argument("--ref", action="append", default=[], help="Reference image path (repeatable)")
    sp_single.set_defaults(func=cmd_single)

    sp_batch = sub.add_parser("batch", help="Run a batch of jobs from a JSON file")
    sp_batch.add_argument("--jobs", required=True, help="Path to JSON array of {id?, out, refs?, prompt|prompt_file}")
    sp_batch.add_argument("--workers", type=int, default=3, help="Concurrent workers (1-6, recommended 2-4)")
    sp_batch.add_argument("--delay", type=float, default=1.0, help="Stagger delay in seconds between initial worker launches")
    sp_batch.set_defaults(func=cmd_batch)

    return p


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
