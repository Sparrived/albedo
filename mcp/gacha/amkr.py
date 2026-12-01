"""Minimal AMKR client (stdlib HTTP, zero extra deps) for gacha card copywriting and illustrations."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger("gacha-amkr")

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def _http_post_sync(
    url: str,
    *,
    body: bytes,
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def _http_get_sync(url: str, *, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "AlbedoGacha/1.0"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def _build_multipart(fields: dict[str, str], files: list[tuple[str, str, bytes, str]]) -> tuple[bytes, str]:
    boundary = f"----AlbedoGacha{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for key, val in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{val}\r\n".encode("utf-8")
        )
    for field_name, filename, content, mime in files:
        chunks.append(
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"{field_name}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n".encode("utf-8")
        )
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class AMKRClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        chat_task: str = "response_generate",
        image_task: str = "image_generate",
        soul_path: Path | None = None,
        portraits_dir: Path | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.chat_task = chat_task.strip() or "response_generate"
        self.image_task = image_task.strip() or "image_generate"
        self.soul_path = soul_path
        self.portraits_dir = portraits_dir

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def read_soul(self) -> str:
        if self.soul_path and self.soul_path.is_file():
            try:
                return self.soul_path.read_text(encoding="utf-8").strip()
            except OSError:
                return ""
        return ""

    def find_portrait(self, name: str) -> Path | None:
        """Find a character portrait image in Albedo's assets/portraits/<name>/ directory."""
        if not self.portraits_dir or not self.portraits_dir.is_dir() or not name:
            return None
        target = name.strip().lower()
        dirs = [p for p in sorted(self.portraits_dir.iterdir()) if p.is_dir()]
        matched_dir = None
        for d in dirs:
            if d.name.lower() == target:
                matched_dir = d
                break
        if matched_dir is None:
            for d in dirs:
                if target in d.name.lower() or d.name.lower() in target:
                    matched_dir = d
                    break
        if matched_dir is not None:
            imgs = sorted(
                p for p in matched_dir.iterdir()
                if p.is_file() and p.suffix.lower() in _IMAGE_EXTS
            )
            if imgs:
                return imgs[0]
        for p in sorted(self.portraits_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in _IMAGE_EXTS and p.stem.lower() == target:
                return p
        return None

    async def chat(self, system_prompt: str, user_prompt: str, *, timeout: float = 90.0) -> str:
        if not self.configured:
            return ""
        soul = self.read_soul()
        full_system = f"{soul}\n\n{system_prompt}" if soul else system_prompt
        payload = json.dumps(
            {
                "model": self.chat_task,
                "messages": [
                    {"role": "system", "content": full_system},
                    {"role": "user", "content": user_prompt},
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            status, raw = await asyncio.to_thread(
                _http_post_sync,
                f"{self.base_url}/v1/chat/completions",
                body=payload,
                headers=headers,
                timeout=timeout,
            )
            if status >= 400:
                log.warning("AMKR chat HTTP %d: %s", status, raw[:200])
                return ""
            data = json.loads(raw.decode("utf-8", errors="replace"))
            choices = data.get("choices") or []
            if not choices:
                return ""
            msg = choices[0].get("message") or {}
            return str(msg.get("content") or "").strip()
        except Exception as exc:
            log.warning("AMKR chat failed: %s", exc)
            return ""

    async def generate_image(
        self,
        prompt: str,
        *,
        reference_paths: list[Path] | None = None,
        timeout: float = 150.0,
    ) -> bytes | None:
        if not self.configured:
            return None
        refs = [p for p in (reference_paths or []) if p and p.is_file()]
        auth = {"Authorization": f"Bearer {self.api_key}"}
        try:
            if not refs:
                body = json.dumps({"model": self.image_task, "prompt": prompt}, ensure_ascii=False).encode("utf-8")
                status, raw = await asyncio.to_thread(
                    _http_post_sync,
                    f"{self.base_url}/v1/images/generations",
                    body=body,
                    headers={**auth, "Content-Type": "application/json"},
                    timeout=timeout,
                )
            else:
                file_parts = []
                for p in refs:
                    mime = mimetypes.guess_type(p.name)[0] or "image/png"
                    file_parts.append(("image", p.name, p.read_bytes(), mime))
                mp_body, mp_ct = _build_multipart({"model": self.image_task, "prompt": prompt}, file_parts)
                status, raw = await asyncio.to_thread(
                    _http_post_sync,
                    f"{self.base_url}/v1/images/edits",
                    body=mp_body,
                    headers={**auth, "Content-Type": mp_ct},
                    timeout=timeout,
                )
                if 400 <= status < 500 and status not in (401, 403, 408, 429):
                    b64_refs = [
                        f"data:{mimetypes.guess_type(p.name)[0] or 'image/png'};base64,"
                        + base64.b64encode(p.read_bytes()).decode("ascii")
                        for p in refs
                    ]
                    jbody = json.dumps(
                        {"model": self.image_task, "prompt": prompt, "image": b64_refs},
                        ensure_ascii=False,
                    ).encode("utf-8")
                    status, raw = await asyncio.to_thread(
                        _http_post_sync,
                        f"{self.base_url}/v1/images/edits",
                        body=jbody,
                        headers={**auth, "Content-Type": "application/json"},
                        timeout=timeout,
                    )
            if status >= 400:
                log.warning("AMKR generate_image HTTP %d: %s", status, raw[:200])
                return None
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            items = parsed.get("data") or []
            if not items:
                return None
            item = items[0]
            if item.get("b64_json"):
                return base64.b64decode(item["b64_json"])
            if item.get("url"):
                dl_status, dl_bytes = await asyncio.to_thread(_http_get_sync, str(item["url"]), timeout=30.0)
                if dl_status < 400 and dl_bytes:
                    return dl_bytes
            return None
        except Exception as exc:
            log.warning("AMKR generate_image failed: %s", exc)
            return None
