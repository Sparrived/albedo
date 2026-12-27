"""Minimal AMKR client (stdlib HTTP, zero extra deps) for gacha card copywriting and illustrations."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import re
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

log = logging.getLogger("gacha-amkr")

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_PORTRAIT_BOT_PFX_RE = re.compile(r"(?i)^bot[\s_-]+")
_PORTRAIT_COMPACT_RE = re.compile(r"[\s_\-·・.]+")


def _strip_invisible(text: str) -> str:
    return _INVISIBLE_RE.sub("", str(text or ""))


def _strip_trailing_parens(text: str) -> str:
    """Strip balanced trailing (...) / （...） groups (including nested ones like `yuzi(BOT 柚子（suakitsu开发）)`)."""
    s = text.strip()
    while s and s[-1] in (")", "）"):
        depth = 0
        cut = -1
        for i in range(len(s) - 1, -1, -1):
            ch = s[i]
            if ch in (")", "）"):
                depth += 1
            elif ch in ("(", "（"):
                depth -= 1
                if depth == 0:
                    cut = i
                    break
        if cut <= 0:
            break
        prefix = s[:cut].strip()
        if not prefix:
            break
        s = prefix
    return s


def _normalize_portrait_key(text: str) -> str:
    s = _strip_invisible(text).strip()
    if not s:
        return ""
    if s.lower().startswith("qq_") and s[3:].isdigit():
        return s[3:]
    s = _strip_trailing_parens(s)
    s = _PORTRAIT_BOT_PFX_RE.sub("", s).strip()
    s = _strip_trailing_parens(s)
    return s.lower().strip()


def _compact_portrait_key(text: str) -> str:
    return _PORTRAIT_COMPACT_RE.sub("", _normalize_portrait_key(text))


def _unquote_yaml_scalar(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        if s[0] == '"':
            try:
                val = json.loads(s)
                if isinstance(val, str):
                    return val
            except ValueError:
                pass
        return s[1:-1]
    return s


def _strip_yaml_comment(line: str) -> str:
    in_quote = ""
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if in_quote:
            if ch == "\\" and in_quote == '"':
                escaped = True
            elif ch == in_quote:
                in_quote = ""
            continue
        if ch in ('"', "'"):
            in_quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def _parse_yaml_flow_list(raw: str) -> list[str]:
    s = raw.strip()
    if not (s.startswith("[") and s.endswith("]")):
        return []
    try:
        loaded = json.loads(s)
        if isinstance(loaded, list):
            return [str(x).strip() for x in loaded if str(x).strip()]
    except ValueError:
        pass
    inner = s[1:-1].strip()
    if not inner:
        return []
    items: list[str] = []
    buf: list[str] = []
    in_quote = ""
    escaped = False
    for ch in inner:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if in_quote:
            buf.append(ch)
            if ch == "\\" and in_quote == '"':
                escaped = True
            elif ch == in_quote:
                in_quote = ""
            continue
        if ch in ('"', "'"):
            in_quote = ch
            buf.append(ch)
        elif ch == ",":
            item = _unquote_yaml_scalar("".join(buf))
            if item:
                items.append(item)
            buf = []
        else:
            buf.append(ch)
    tail = _unquote_yaml_scalar("".join(buf))
    if tail:
        items.append(tail)
    return items


def _parse_aliases_yaml(raw_text: str) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Parse `assets/portraits/aliases.yaml` without external deps.

    Returns (structured_aliases: canon -> [aliases], flat_aliases: alias -> canon).
    """
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(raw_text)
        if isinstance(data, dict):
            nested = data.get("aliases")
            if isinstance(nested, dict):
                structured = {
                    str(k).strip(): [str(v).strip() for v in vals if str(v).strip()]
                    for k, vals in nested.items()
                    if isinstance(vals, list)
                }
                return structured, {}
            flat = {
                str(k).strip(): str(v).strip()
                for k, v in data.items()
                if isinstance(v, (str, int)) and str(v).strip()
            }
            return {}, flat
    except Exception:
        pass

    structured: dict[str, list[str]] = {}
    flat: dict[str, str] = {}
    in_aliases_section = False
    aliases_indent = 0
    current_canon = ""

    for raw_line in raw_text.splitlines():
        cleaned = _strip_yaml_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        stripped = cleaned.strip()

        if indent == 0 and stripped.startswith("aliases:") and stripped[len("aliases:") :].strip() == "":
            in_aliases_section = True
            aliases_indent = 0
            current_canon = ""
            continue

        if in_aliases_section:
            if indent <= aliases_indent and not stripped.startswith("-"):
                in_aliases_section = False
                current_canon = ""
            else:
                if stripped.startswith("- "):
                    if current_canon:
                        val = _unquote_yaml_scalar(stripped[2:])
                        if val:
                            structured.setdefault(current_canon, []).append(val)
                    continue
                if ":" in stripped:
                    key_part, val_part = stripped.split(":", 1)
                    canon = _unquote_yaml_scalar(key_part)
                    val_s = val_part.strip()
                    current_canon = canon
                    if val_s.startswith("["):
                        structured.setdefault(canon, []).extend(_parse_yaml_flow_list(val_s))
                    elif val_s:
                        v = _unquote_yaml_scalar(val_s)
                        if v:
                            structured.setdefault(canon, []).append(v)
                    else:
                        structured.setdefault(canon, [])
                continue

        if ":" in stripped:
            key_part, val_part = stripped.split(":", 1)
            k = _unquote_yaml_scalar(key_part)
            v = _unquote_yaml_scalar(val_part)
            if k and v:
                flat[k] = v

    return structured, flat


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
        vision_task: str = "image_caption",
        soul_path: Path | None = None,
        portraits_dir: Path | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.chat_task = chat_task.strip() or "response_generate"
        self.image_task = image_task.strip() or "image_generate"
        self.vision_task = vision_task.strip() or "image_caption"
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

    def _list_portraits(self) -> dict[str, Path]:
        if not self.portraits_dir or not self.portraits_dir.is_dir():
            return {}
        catalog: dict[str, Path] = {}
        for d in sorted(self.portraits_dir.iterdir()):
            if d.is_dir():
                imgs = sorted(
                    p for p in d.iterdir()
                    if p.is_file() and p.suffix.lower() in _IMAGE_EXTS
                )
                if imgs:
                    catalog[d.name] = imgs[0]
        for p in sorted(self.portraits_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in _IMAGE_EXTS and p.stem not in catalog:
                catalog[p.stem] = p
        return catalog

    def _portrait_aliases(self, catalog: dict[str, Path]) -> dict[str, list[str]]:
        if not self.portraits_dir or not catalog:
            return {}
        alias_file = self.portraits_dir / "aliases.yaml"
        if not alias_file.is_file():
            return {}
        try:
            raw = alias_file.read_text(encoding="utf-8")
        except OSError:
            return {}

        canon_lower = {k.lower(): k for k in catalog}

        def resolve_canon(raw_canon: str) -> str:
            c = raw_canon.strip()
            if not c:
                return ""
            if c in catalog:
                return c
            return canon_lower.get(c.lower(), "")

        out: dict[str, list[str]] = {}
        seen: dict[str, set[str]] = {}

        def add(canon: str, alias: str) -> None:
            al = alias.strip()
            if not al or al.lower() == canon.lower():
                return
            bucket = seen.setdefault(canon, set())
            lk = al.lower()
            if lk in bucket:
                return
            bucket.add(lk)
            out.setdefault(canon, []).append(al)

        structured, flat = _parse_aliases_yaml(raw)
        if structured:
            for raw_canon, vals in structured.items():
                canon = resolve_canon(raw_canon)
                if not canon:
                    continue
                for al in vals:
                    add(canon, al)
            return out
        for al, raw_canon in flat.items():
            canon = resolve_canon(raw_canon)
            if canon:
                add(canon, al)
        return out

    def find_portrait(self, name: str) -> Path | None:
        """Resolve a character name, nickname, QQ ID, or group card via `assets/portraits/` and `aliases.yaml`.

        Mirrors Albedo's `Workspace.ResolvePortrait` without dangerous raw substring matching
        (so e.g. `BOT 柚子（suakitsu开发）` never falsely matches `suakitsu`).
        """
        q = _strip_invisible(name).strip()
        if not q:
            return None
        catalog = self._list_portraits()
        if not catalog:
            return None

        # 1. Exact / case-insensitive canonical directory or file key
        if q in catalog:
            return catalog[q]
        ql = q.lower()
        for k, p in catalog.items():
            if k.lower() == ql:
                return p

        bare_uid = q[3:] if ql.startswith("qq_") and q[3:].isdigit() else (q if q.isdigit() else "")
        q_norm = _normalize_portrait_key(q)
        q_compact = _compact_portrait_key(q)
        aliases = self._portrait_aliases(catalog)

        # 2. Exact / case-insensitive alias match (including bare QQ UID)
        for canon in sorted(aliases):
            for al in aliases[canon]:
                allower = al.lower()
                if allower == ql or (bare_uid and allower == bare_uid):
                    return catalog[canon]

        # 3. Normalized / compact alias match
        for canon in sorted(aliases):
            for al in aliases[canon]:
                al_norm = _normalize_portrait_key(al)
                if (q_norm and al_norm == q_norm) or (q_compact and _compact_portrait_key(al) == q_compact):
                    return catalog[canon]

        # 4. Normalized / compact canonical key match (e.g. `BOT yuki(BOT yuki（池宇健开发）)` -> `Yuki`)
        for k in sorted(catalog):
            if q_norm and _normalize_portrait_key(k) == q_norm:
                return catalog[k]
        for k in sorted(catalog):
            if q_compact and _compact_portrait_key(k) == q_compact:
                return catalog[k]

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
        size: str = "1536x1024",
        timeout: float = 150.0,
    ) -> bytes | None:
        if not self.configured:
            return None
        refs = [p for p in (reference_paths or []) if p and p.is_file()]
        auth = {"Authorization": f"Bearer {self.api_key}"}
        req_size = (size or "").strip()

        async def _call_once(use_size: str) -> tuple[int, bytes]:
            if not refs:
                payload_obj: dict[str, Any] = {"model": self.image_task, "prompt": prompt}
                if use_size:
                    payload_obj["size"] = use_size
                body = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")
                return await asyncio.to_thread(
                    _http_post_sync,
                    f"{self.base_url}/v1/images/generations",
                    body=body,
                    headers={**auth, "Content-Type": "application/json"},
                    timeout=timeout,
                )
            file_parts = []
            for p in refs:
                mime = mimetypes.guess_type(p.name)[0] or "image/png"
                file_parts.append(("image", p.name, p.read_bytes(), mime))
            fields: dict[str, str] = {"model": self.image_task, "prompt": prompt}
            if use_size:
                fields["size"] = use_size
            mp_body, mp_ct = _build_multipart(fields, file_parts)
            st, rw = await asyncio.to_thread(
                _http_post_sync,
                f"{self.base_url}/v1/images/edits",
                body=mp_body,
                headers={**auth, "Content-Type": mp_ct},
                timeout=timeout,
            )
            if 400 <= st < 500 and st not in (401, 403, 408, 429):
                b64_refs = [
                    f"data:{mimetypes.guess_type(p.name)[0] or 'image/png'};base64,"
                    + base64.b64encode(p.read_bytes()).decode("ascii")
                    for p in refs
                ]
                jobj: dict[str, Any] = {"model": self.image_task, "prompt": prompt, "image": b64_refs}
                if use_size:
                    jobj["size"] = use_size
                jbody = json.dumps(jobj, ensure_ascii=False).encode("utf-8")
                st, rw = await asyncio.to_thread(
                    _http_post_sync,
                    f"{self.base_url}/v1/images/edits",
                    body=jbody,
                    headers={**auth, "Content-Type": "application/json"},
                    timeout=timeout,
                )
            return st, rw

        try:
            status, raw = await _call_once(req_size)
            # If upstream rejects optional `size` (HTTP 400/422), retry cleanly with default params
            if req_size and status in (400, 422):
                log.info("AMKR generate_image retrying without size=%s after HTTP %d", req_size, status)
                status, raw = await _call_once("")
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

    async def review_image(
        self,
        image_bytes: bytes,
        *,
        expected_scene: str,
        card_title: str = "",
        is_relic: bool = False,
        art_canvas: dict[str, Any] | None = None,
        timeout: float = 45.0,
    ) -> dict[str, Any] | None:
        """Vision quality check for a generated card illustration.

        Returns `{"ok": bool, "score": int(1..10), "issues": list[str], "fix_hint": str}`,
        or `None` when vision QC is unavailable/transiently fails (fail-open).
        """
        if not self.configured or not self.vision_task or not image_bytes:
            return None

        # Downscale preview to lightweight JPEG (~50-80 KB) and validate aspect ratio against card's real slot
        mime = "image/png"
        encoded_bytes = image_bytes
        aspect_issue = ""
        aspect_fix = ""
        canvas = art_canvas or {}
        min_r = float(canvas.get("min_ratio") or 0.0)
        max_r = float(canvas.get("max_ratio") or 0.0)
        canvas_label = str(canvas.get("label") or "")
        canvas_framing = str(canvas.get("prompt_framing") or "")
        try:
            from io import BytesIO
            from PIL import Image

            with Image.open(BytesIO(image_bytes)) as im:
                orig_w, orig_h = im.size
                if max(orig_w, orig_h) >= 512 and min_r > 0 and max_r > 0:
                    ratio = orig_w / max(1, orig_h)
                    if ratio < min_r or ratio > max_r:
                        aspect_issue = (
                            f"画面比例与卡面插画区不匹配（实际 {orig_w}x{orig_h}，比例 {ratio:.2f}；"
                            f"本卡需要 {canvas_label or f'{min_r:.2f}~{max_r:.2f}'}），进框会严重裁切主体"
                        )
                        aspect_fix = canvas_framing or f"必须严格按照 {canvas_label} 构图并铺满画布。"
                im = im.convert("RGB")
                if max(im.size) > 768:
                    im.thumbnail((768, 768))
                out = BytesIO()
                im.save(out, format="JPEG", quality=82)
                encoded_bytes = out.getvalue()
                mime = "image/jpeg"
        except Exception:
            pass

        b64 = base64.b64encode(encoded_bytes).decode("ascii")
        data_uri = f"data:{mime};base64,{b64}"
        relic_rule = (
            "本卡是器物/静物特写卡，若画面出现明显无关路人或怪异人脸应判为不通过。"
            if is_relic
            else "检查所有人物与动物的身体结构、四肢衣袖连接及左右手方向是否自然完整。"
        )
        system_prompt = (
            "你是收藏卡插画质检员。请严格但务实地检查这张刚生成的 AI 插画是否存在【一眼出戏的明显硬伤】。\n"
            "仅在存在以下明显缺陷时判 ok=false（并给 <=5 分）：\n"
            "1. 解剖或衣物结构严重畸变：双头/多头动物或人物、多余四肢/手臂/尾巴、凭空悬空不连着任何身体的断手/断臂、"
            "衣袖凭空断开或长出多余袖口、左右手反长（拇指朝向错位）、严重扭曲崩坏的五官或明显多指畸形；\n"
            "2. 内置画框与画面污染：图片四周自带金色花纹画框/卡片外框/装饰边框、意外生成的乱码文字或伪汉字牌匾、"
            "水印、拼贴头像方框、莫名分格裂图；\n"
            "3. 严重跑题或坏图：整图糊成废片/纯色、核心人物遗漏或明显违背场景描述。" + relic_rule + "\n"
            "注意：正常画风夸张、光影氛围或轻微细节差异请放行（ok=true，给 6-10 分），不要吹毛求疵。\n"
            "只输出一个 JSON 对象，不要任何多余文字：\n"
            '{"ok": true, "score": 8, "issues": [], "fix_hint": ""}\n'
            "若 ok=false，请在 issues 里用简短中文列清具体硬伤（如「猫咪长了两个头」「图片四周自带金色装饰画框」「衣袖断开且左右手反长」），"
            "并在 fix_hint 里给出 1 句可直接追加进重绘提示词的明确修正要求。"
        )
        user_text = (
            f"卡片标题：{card_title or '未命名'}\n"
            f"期望画面：{expected_scene[:320]}\n"
            "请仔细检查附带插画是否存在上述明显硬伤并输出 JSON。"
        )
        payload = json.dumps(
            {
                "model": self.vision_task,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": user_text},
                            {"type": "image_url", "image_url": {"url": data_uri}},
                        ],
                    },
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
                log.warning("AMKR review_image HTTP %d: %s", status, raw[:200])
                return None
            data = json.loads(raw.decode("utf-8", errors="replace"))
            choices = data.get("choices") or []
            if not choices:
                return None
            content = str((choices[0].get("message") or {}).get("content") or "").strip()
            start = content.find("{")
            end = content.rfind("}")
            if start < 0 or end <= start:
                return None
            parsed = json.loads(content[start : end + 1])
            if not isinstance(parsed, dict):
                return None
            raw_issues = parsed.get("issues")
            issues = (
                [str(x).strip() for x in raw_issues if str(x).strip()][:5]
                if isinstance(raw_issues, list)
                else ([str(raw_issues).strip()] if raw_issues else [])
            )
            try:
                score = max(1, min(10, int(parsed.get("score") or (8 if parsed.get("ok") else 3))))
            except (TypeError, ValueError):
                score = 8 if parsed.get("ok") else 3
            ok_val = bool(parsed.get("ok"))
            fix_hint_val = str(parsed.get("fix_hint") or "").strip()[:240]
            if aspect_issue:
                issues = [aspect_issue, *issues][:5]
                ok_val = False
                score = min(score, 5)
                if aspect_fix and aspect_fix[:10] not in fix_hint_val:
                    fix_hint_val = (aspect_fix + " " + fix_hint_val).strip()[:240]
            return {
                "ok": ok_val,
                "score": score,
                "issues": issues,
                "fix_hint": fix_hint_val,
            }
        except Exception as exc:
            log.warning("AMKR review_image failed: %s", exc)
            return None
