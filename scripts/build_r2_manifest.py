#!/usr/bin/env python3
"""Build a Cloudflare R2-ready manifest.json and separate .webp image packs from QB JSON files."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any

DATA_IMG_RE = re.compile(r"^data:image/(webp|png|jpeg|jpg|gif);base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE)
SAFE_ID_RE = re.compile(r"[^a-z0-9_-]+")


def slugify_id(name: str) -> str:
    slug = SAFE_ID_RE.sub("_", name.strip().lower()).strip("_")
    return slug or "book"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def extract_image(data_url: str, img_dir: Path, stem: str) -> str | None:
    m = DATA_IMG_RE.match(data_url.strip())
    if not m:
        return None
    ext = m.group(1).lower()
    if ext == "jpeg":
        ext = "jpg"
    raw = base64.b64decode("".join(m.group(2).split()), validate=False)
    img_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()[:12]
    fname = f"{stem}_{digest}.{ext}"
    (img_dir / fname).write_bytes(raw)
    return fname


def unique_book_id(stem: str, used_ids: set[str]) -> str:
    base = SAFE_ID_RE.sub("_", stem.strip().lower()).strip("_")
    if not base or base in used_ids:
        digest = sha256_bytes(stem.encode("utf-8"))[:8]
        candidate = f"{base or 'book'}_{digest}"
    else:
        candidate = base
    while candidate in used_ids:
        candidate = f"{candidate}_{len(used_ids)}"
    used_ids.add(candidate)
    return candidate


def process_book(src_path: Path, out_dir: Path, base_url: str, version: str, used_ids: set[str] | None = None) -> dict[str, Any] | None:
    raw_obj = json.loads(src_path.read_text(encoding="utf-8"))
    if isinstance(raw_obj, list):
        raw_obj = {"book_name": src_path.stem, "questions": raw_obj}
    questions = raw_obj.get("questions") or []
    if not questions:
        return None
    book_name = str(raw_obj.get("book_name") or src_path.stem).strip()
    if used_ids is None:
        used_ids = set()
    book_id = unique_book_id(src_path.stem, used_ids)
    img_dir = out_dir / "images" / book_id
    out_questions: list[dict[str, Any]] = []
    image_count = 0

    for idx, q in enumerate(questions):
        item = dict(q)
        item.pop("image_ref", None)
        item.pop("solve_image_ref", None)
        q_key = slugify_id(str(item.get("content_hash") or item.get("id") or idx))[:24]

        for field, out_field in (("image", "image_file"), ("solve_image", "solve_image_file")):
            val = item.get(field)
            if isinstance(val, str) and val.startswith("data:image/"):
                fname = extract_image(val, img_dir, f"{q_key}_{field}")
                if fname:
                    item[out_field] = fname
                    item[field] = None
                    image_count += 1
        out_questions.append(item)

    out_payload = {
        "book_name": book_name,
        "book_analysis": raw_obj.get("book_analysis") or [],
        "questions": out_questions,
    }
    books_dir = out_dir / "books"
    books_dir.mkdir(parents=True, exist_ok=True)
    book_filename = f"{book_id}.json"
    book_bytes = json.dumps(out_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    (books_dir / book_filename).write_bytes(book_bytes)

    clean_base = base_url.rstrip("/")
    entry: dict[str, Any] = {
        "id": book_id,
        "name": book_name,
        "version": version,
        "question_count": len(out_questions),
        "image_count": image_count,
        "size_bytes": len(book_bytes),
        "sha256": sha256_bytes(book_bytes),
        "json_url": f"{clean_base}/books/{book_filename}",
    }
    if image_count > 0:
        entry["images_base_url"] = f"{clean_base}/images/{book_id}"
    return entry


def build_manifest(input_dir: Path, out_dir: Path, base_url: str, version: str) -> dict[str, Any]:
    if not base_url.startswith("https://"):
        raise ValueError("base_url must start with https://")
    json_files = sorted(
        p for p in input_dir.glob("*.json")
        if p.name != "manifest.json" and not p.name.endswith("_progress.json")
    )
    used_ids: set[str] = set()
    books = []
    for p in json_files:
        entry = process_book(p, out_dir, base_url, version, used_ids)
        if entry is not None:
            books.append(entry)
    manifest = {
        "schema_version": 1,
        "version": version,
        "books": books,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Cloudflare R2 manifest.json and separate image packs.")
    parser.add_argument("--input-dir", required=True, type=Path, help="Folder containing source <book>.json files")
    parser.add_argument("--out-dir", required=True, type=Path, help="Output folder ready to upload to Cloudflare R2")
    parser.add_argument("--base-url", required=True, help="HTTPS base URL of the R2 custom domain (e.g. https://cdn.example.com)")
    parser.add_argument("--version", default="1.0.0", help="Catalog/book version string")
    args = parser.parse_args()
    manifest = build_manifest(args.input_dir, args.out_dir, args.base_url, args.version)
    print(f"Generated manifest.json with {len(manifest['books'])} book(s) in {args.out_dir}")


if __name__ == "__main__":
    main()
