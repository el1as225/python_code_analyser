#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
codebase_packager.py

Packt eine Codebase in:
1) eine große Textdatei
2) eine JSONL-Datei mit gechunkten Dokumenten

Dabei wird die vorhandene .gitignore respektiert, indem Git selbst verwendet wird:
    git ls-files --cached --others --exclude-standard

Getestet/geeignet für Python 3.12.6

Beispiel:
    python codebase_packager.py --repo . --out ./ai_export

Optional:
    python codebase_packager.py --repo . --out ./ai_export --max-file-size-kb 512 --chunk-size 1200
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


DEFAULT_EXCLUDE_DIRS = {
    ".git",
    ".next",
    "node_modules",
    "dist",
    "build",
    "coverage",
    ".turbo",
    ".vercel",
    ".cache",
    "__pycache__",
    ".idea",
    ".vscode",
}

DEFAULT_EXCLUDE_FILES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "Cargo.lock",
    "poetry.lock",
    ".DS_Store",
}

TEXT_EXTENSIONS = {
    ".py", ".pyi",
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
    ".html", ".htm", ".css", ".scss", ".sass", ".less",
    ".json", ".jsonc",
    ".md", ".mdx", ".txt", ".rst",
    ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf",
    ".env", ".env.example",
    ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd",
    ".sql",
    ".c", ".h", ".cpp", ".hpp", ".cc", ".hh",
    ".java", ".kt", ".kts",
    ".go", ".rs",
    ".php",
    ".rb",
    ".swift",
    ".xml", ".svg",
    ".dockerfile", ".gitignore", ".gitattributes",
}

# Dateiendungen, die wir fast sicher als binär behandeln wollen
BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    ".pdf",
    ".zip", ".7z", ".rar", ".gz", ".tar", ".tgz",
    ".mp3", ".wav", ".ogg", ".flac",
    ".mp4", ".mov", ".avi", ".mkv", ".webm",
    ".exe", ".dll", ".so", ".dylib",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".class", ".jar",
    ".pyc", ".pyo",
    ".bin", ".dat",
    ".db", ".sqlite", ".sqlite3",
}

CONTROL_CHARS = set(range(0, 9)) | set(range(14, 32))


@dataclass(slots=True)
class FileEntry:
    rel_path: str
    abs_path: Path
    size_bytes: int


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Packt eine Codebase in TXT + JSONL und respektiert .gitignore."
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path("."),
        help="Pfad zum Git-Repo (default: aktuelles Verzeichnis).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("./ai_export"),
        help="Ausgabeordner (default: ./ai_export).",
    )
    parser.add_argument(
        "--encoding",
        type=str,
        default="utf-8",
        help="Bevorzugtes Dateencoding beim Lesen (default: utf-8).",
    )
    parser.add_argument(
        "--max-file-size-kb",
        type=int,
        default=1024,
        help="Maximale Dateigröße pro Datei in KB (default: 1024).",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=1200,
        help="Zielgröße pro Chunk in Zeichen (default: 1200).",
    )
    parser.add_argument(
        "--chunk-overlap",
        type=int,
        default=150,
        help="Zeichen-Overlap zwischen Chunks (default: 150).",
    )
    parser.add_argument(
        "--include-lockfiles",
        action="store_true",
        help="Lockfiles ebenfalls mit aufnehmen.",
    )
    parser.add_argument(
        "--include-hidden",
        action="store_true",
        help="Versteckte Dateien zusätzlich erlauben (sofern Git sie liefert).",
    )
    parser.add_argument(
        "--no-jsonl",
        action="store_true",
        help="Keine JSONL-Datei erzeugen.",
    )
    parser.add_argument(
        "--no-txt",
        action="store_true",
        help="Keine TXT-Datei erzeugen.",
    )
    return parser.parse_args()


def run_git_ls_files(repo: Path) -> list[str]:
    """
    Holt alle Dateien, die Git als relevant ansieht:
    - tracked
    - untracked
    - aber NICHT .gitignore-matches
    """
    cmd = [
        "git",
        "-C",
        str(repo),
        "ls-files",
        "--cached",
        "--others",
        "--exclude-standard",
    ]

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        raise RuntimeError(
            "Konnte Git-Dateiliste nicht lesen. "
            "Stelle sicher, dass der Pfad ein Git-Repo ist und git installiert ist.\n"
            f"stderr: {result.stderr.strip()}"
        )

    files = [line.strip()
             for line in result.stdout.splitlines() if line.strip()]
    return files


def is_probably_binary(path: Path) -> bool:
    ext = path.suffix.lower()

    if ext in BINARY_EXTENSIONS:
        return True

    mime, _ = mimetypes.guess_type(path.name)
    if mime and not mime.startswith("text"):
        if any(
            mime.startswith(prefix)
            for prefix in (
                "image/",
                "audio/",
                "video/",
                "font/",
                "application/pdf",
                "application/zip",
                "application/octet-stream",
            )
        ):
            return True

    try:
        with path.open("rb") as f:
            sample = f.read(4096)
    except OSError:
        return True

    if b"\x00" in sample:
        return True

    bad = sum(byte in CONTROL_CHARS for byte in sample)
    if sample and (bad / len(sample)) > 0.10:
        return True

    return False


def should_skip_path(
    rel_path: str,
    abs_path: Path,
    max_file_size_bytes: int,
    include_lockfiles: bool,
    include_hidden: bool,
) -> bool:
    parts = Path(rel_path).parts

    if not include_hidden:
        for part in parts:
            if part.startswith(".") and part not in {".env.example", ".gitignore", ".gitattributes"}:
                if part != ".github":
                    return True

    if any(part in DEFAULT_EXCLUDE_DIRS for part in parts):
        return True

    if abs_path.name in DEFAULT_EXCLUDE_FILES and not include_lockfiles:
        return True

    if abs_path.is_dir():
        return True

    try:
        size = abs_path.stat().st_size
    except OSError:
        return True

    if size > max_file_size_bytes:
        return True

    ext = abs_path.suffix.lower()

    # Dateien ohne Extension dürfen mit rein, wenn sie textuell sind
    if ext and ext in BINARY_EXTENSIONS:
        return True

    if is_probably_binary(abs_path):
        return True

    return False


def safe_read_text(path: Path, preferred_encoding: str = "utf-8") -> str | None:
    encodings_to_try = [preferred_encoding,
                        "utf-8", "utf-8-sig", "cp1252", "latin-1"]

    for enc in dict.fromkeys(encodings_to_try):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
        except OSError:
            return None

    return None


def collect_files(
    repo: Path,
    max_file_size_bytes: int,
    include_lockfiles: bool,
    include_hidden: bool,
) -> list[FileEntry]:
    rel_files = run_git_ls_files(repo)
    entries: list[FileEntry] = []

    for rel in rel_files:
        abs_path = repo / rel

        if not abs_path.exists():
            continue

        if should_skip_path(
            rel_path=rel,
            abs_path=abs_path,
            max_file_size_bytes=max_file_size_bytes,
            include_lockfiles=include_lockfiles,
            include_hidden=include_hidden,
        ):
            continue

        try:
            size = abs_path.stat().st_size
        except OSError:
            continue

        entries.append(
            FileEntry(
                rel_path=rel.replace("\\", "/"),
                abs_path=abs_path,
                size_bytes=size,
            )
        )

    entries.sort(key=lambda x: x.rel_path.lower())
    return entries


def chunk_text(text: str, chunk_size: int, overlap: int) -> list[str]:
    if chunk_size <= 0:
        raise ValueError("chunk_size muss > 0 sein.")
    if overlap < 0:
        raise ValueError("chunk_overlap darf nicht negativ sein.")
    if overlap >= chunk_size:
        raise ValueError("chunk_overlap muss kleiner als chunk_size sein.")

    text = text.strip()
    if not text:
        return []

    chunks: list[str] = []
    start = 0
    text_len = len(text)

    while start < text_len:
        end = min(start + chunk_size, text_len)
        chunk = text[start:end]

        if end < text_len:
            last_break = max(
                chunk.rfind("\n\n"),
                chunk.rfind("\n"),
                chunk.rfind(". "),
                chunk.rfind(" "),
            )
            if last_break > max(100, chunk_size // 3):
                end = start + last_break + 1
                chunk = text[start:end]

        chunk = chunk.strip()
        if chunk:
            chunks.append(chunk)

        if end >= text_len:
            break

        start = max(end - overlap, start + 1)

    return chunks


def write_txt_bundle(
    files: Iterable[FileEntry],
    out_path: Path,
    preferred_encoding: str,
) -> tuple[int, int]:
    file_count = 0
    char_count = 0

    with out_path.open("w", encoding="utf-8") as out:
        out.write("# CODEBASE EXPORT\n")
        out.write("# Dieses File wurde automatisch erzeugt.\n\n")

        for entry in files:
            content = safe_read_text(entry.abs_path, preferred_encoding)
            if content is None:
                continue

            file_count += 1
            char_count += len(content)

            out.write("=" * 100 + "\n")
            out.write(f"FILE: {entry.rel_path}\n")
            out.write(f"SIZE_BYTES: {entry.size_bytes}\n")
            out.write("=" * 100 + "\n\n")
            out.write(content)
            if not content.endswith("\n"):
                out.write("\n")
            out.write("\n")

    return file_count, char_count


def write_jsonl_chunks(
    files: Iterable[FileEntry],
    out_path: Path,
    preferred_encoding: str,
    chunk_size: int,
    chunk_overlap: int,
) -> tuple[int, int]:
    doc_count = 0
    chunk_count = 0

    with out_path.open("w", encoding="utf-8") as out:
        for entry in files:
            content = safe_read_text(entry.abs_path, preferred_encoding)
            if content is None:
                continue

            doc_count += 1
            chunks = chunk_text(
                content, chunk_size=chunk_size, overlap=chunk_overlap)

            for idx, chunk in enumerate(chunks):
                record = {
                    "id": f"{entry.rel_path}::chunk_{idx}",
                    "path": entry.rel_path,
                    "chunk_index": idx,
                    "size_bytes": entry.size_bytes,
                    "extension": entry.abs_path.suffix.lower(),
                    "text": chunk,
                }
                out.write(json.dumps(record, ensure_ascii=False) + "\n")
                chunk_count += 1

    return doc_count, chunk_count


def write_manifest(
    out_path: Path,
    repo: Path,
    files: list[FileEntry],
    args: argparse.Namespace,
    txt_written: bool,
    jsonl_written: bool,
) -> None:
    manifest = {
        "repo": str(repo.resolve()),
        "file_count": len(files),
        "outputs": {
            "txt": txt_written,
            "jsonl": jsonl_written,
        },
        "settings": {
            "max_file_size_kb": args.max_file_size_kb,
            "chunk_size": args.chunk_size,
            "chunk_overlap": args.chunk_overlap,
            "include_lockfiles": args.include_lockfiles,
            "include_hidden": args.include_hidden,
        },
        "files": [
            {
                "path": entry.rel_path,
                "size_bytes": entry.size_bytes,
            }
            for entry in files
        ],
    }

    out_path.write_text(json.dumps(
        manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    args = parse_args()

    repo = args.repo.resolve()
    out_dir = args.out.resolve()

    if not repo.exists():
        print(f"[ERROR] Repo-Pfad existiert nicht: {repo}", file=sys.stderr)
        return 1

    if not (repo / ".git").exists():
        print(
            f"[ERROR] Kein .git-Verzeichnis gefunden in: {repo}\n"
            "Das Script erwartet ein Git-Repo, damit .gitignore sauber respektiert wird.",
            file=sys.stderr,
        )
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)

    max_file_size_bytes = args.max_file_size_kb * 1024

    try:
        files = collect_files(
            repo=repo,
            max_file_size_bytes=max_file_size_bytes,
            include_lockfiles=args.include_lockfiles,
            include_hidden=args.include_hidden,
        )
    except RuntimeError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if not files:
        print("[WARN] Keine passenden Dateien gefunden.")
        return 0

    txt_written = False
    jsonl_written = False

    txt_path = out_dir / "codebase_bundle.txt"
    jsonl_path = out_dir / "codebase_chunks.jsonl"
    manifest_path = out_dir / "manifest.json"

    print(f"[INFO] Gefundene Dateien: {len(files)}")

    if not args.no_txt:
        txt_files, txt_chars = write_txt_bundle(
            files=files,
            out_path=txt_path,
            preferred_encoding=args.encoding,
        )
        txt_written = True
        print(f"[OK] TXT geschrieben: {txt_path}")
        print(f"[INFO] TXT enthält {txt_files} Dateien / {txt_chars} Zeichen")

    if not args.no_jsonl:
        jsonl_docs, jsonl_chunks = write_jsonl_chunks(
            files=files,
            out_path=jsonl_path,
            preferred_encoding=args.encoding,
            chunk_size=args.chunk_size,
            chunk_overlap=args.chunk_overlap,
        )
        jsonl_written = True
        print(f"[OK] JSONL geschrieben: {jsonl_path}")
        print(
            f"[INFO] JSONL enthält {jsonl_docs} Dateien / {jsonl_chunks} Chunks")

    write_manifest(
        out_path=manifest_path,
        repo=repo,
        files=files,
        args=args,
        txt_written=txt_written,
        jsonl_written=jsonl_written,
    )
    print(f"[OK] Manifest geschrieben: {manifest_path}")

    print("\nFertig.")
    print("Für AI-Analyse kannst du meist direkt 'codebase_bundle.txt' hochladen.")
    print("Für Vector-Search / Embeddings ist 'codebase_chunks.jsonl' gedacht.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
