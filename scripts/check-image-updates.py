#!/usr/bin/env python3
"""Check and optionally update container image references in Kubernetes manifests."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import difflib
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any


# Inline comment stripping that preserves quotes.
INLINE_COMMENT_RE = re.compile(r"""^(?P<body>(?:[^"'#]|"[^"]*"|'[^']*')*?)(?:\s+#(?P<comment>.*))?$""")
FLUX_POLICY_RE = re.compile(r'\{\s*"\$imagepolicy"\s*:')

# Single-line image fields: image:, imageName:, livekitImage:, jwtImage:, etc.
SINGLE_IMAGE_LINE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<list_dash>-\s+)?"
    r"(?P<key>(?:image|imageName|[a-z][A-Za-z0-9]*Image)):\s*"
    r"(?P<quote>['\"]?)(?P<value>(?!\{\{)[^\s'\"]+)(?P=quote)\s*$"
)
REFERENCE_LINE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<list_dash>-\s+)?reference:\s*"
    r"(?P<quote>['\"]?)(?P<value>(?!\{\{)[^\s'\"]+)(?P=quote)\s*$"
)
REGISTRY_LINE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<list_dash>-\s+)?registry:\s*"
    r"(?P<quote>['\"]?)(?P<value>[^\s'\"]*)(?P=quote)\s*$"
)
REPOSITORY_LINE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<list_dash>-\s+)?repository:\s*"
    r"(?P<quote>['\"]?)(?P<value>[^\s'\"]+)(?P=quote)\s*$"
)
TAG_LINE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<list_dash>-\s+)?(?P<key>tag|newTag):\s*"
    r"(?P<quote>['\"]?)(?P<value>[^\s'\"]*)(?P=quote)\s*$"
)
DIGEST_LINE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<list_dash>-\s+)?(?P<key>digest|sha):\s*"
    r"(?P<quote>['\"]?)(?P<value>(?:sha256:)?[a-f0-9]{64})(?P=quote)\s*$",
    re.IGNORECASE,
)
KUSTOMIZE_NAME_LINE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<list_dash>-\s+)?(?P<key>name|newName):\s*"
    r"(?P<quote>['\"]?)(?P<value>[^\s'\"]+)(?P=quote)\s*$"
)
PATCH_IMAGE_PATH_RE = re.compile(
    r"^(?P<indent>\s*)(?P<list_dash>-\s+)?path:\s*['\"]?/.*/(?:image|imageName)['\"]?\s*$"
)
PATCH_VALUE_LINE_RE = re.compile(
    r"^(?P<indent>\s*)(?P<list_dash>-\s+)?value:\s*"
    r"(?P<quote>['\"]?)(?P<value>(?!\{\{)[^\s'\"]+)(?P=quote)\s*$"
)
KIND_LINE_RE = re.compile(r"^kind:\s*(?P<kind>[A-Za-z0-9_-]+)\s*$")
KEY_RE = re.compile(r"^(?P<indent>\s*)(?P<list_dash>-\s+)?(?P<key>[A-Za-z0-9_.-]+):(?:\s|$)")

IMAGE_RE = re.compile(
    r"^(?P<repository>(?:[a-z0-9.-]+(?::[0-9]+)?/)?[a-z0-9._-]+(?:/[a-z0-9._-]+)*?)"
    r"(?::(?P<tag>[^@]+))?(?:@(?P<digest>sha256:[a-f0-9]{64}))?$",
    re.IGNORECASE,
)

VERSION_RE = re.compile(
    r"^(?P<prefix>v?)(?P<numbers>\d+(?:\.\d+){0,3})(?P<suffix>[-_].*)?$"
)
NUMERIC_SUFFIX_RE = re.compile(r"^(?P<stem>[-_][A-Za-z_-]*?)(?P<rev>\d+)$")
PRERELEASE_RE = re.compile(
    r"(?:^|[-_.])(alpha|beta|rc|dev|nightly|canary|preview|snapshot|test|next|pre)(?:[-_.\d]|$)",
    re.IGNORECASE,
)
HEX_SHA_TAG_RE = re.compile(r"^(?:sha-)?[a-f0-9]{7,64}$", re.IGNORECASE)

SINGLE_IMAGE_KEYS = {"image", "imageName"}
PRUNE_UPDATE_TYPES = ("unpinned", "digest", "patch", "minor", "major", "tag")


@dataclass(frozen=True)
class Location:
    path: str
    line: int


@dataclass(frozen=True)
class EditTarget:
    """Exact file coordinates needed to preview or apply an update."""

    path: str
    value_kind: str
    raw_value: str
    line: int
    tag_line: int | None = None
    tag_raw: str | None = None
    digest_line: int | None = None
    digest_raw: str | None = None
    digest_key: str | None = None
    digest_bare: bool = False
    source_key: str | None = None
    flux_managed: bool = False


@dataclass(frozen=True)
class ImageReference:
    repository: str
    tag: str
    digest: str | None
    tag_omitted: bool = False

    @property
    def is_digest_only(self) -> bool:
        return self.tag_omitted and self.digest is not None

    @property
    def tag_reference(self) -> str:
        if self.tag:
            return f"{self.repository}:{self.tag}"
        return self.repository

    @property
    def full_reference(self) -> str:
        if self.is_digest_only:
            return f"{self.repository}@{self.digest}"
        if self.digest:
            return f"{self.tag_reference}@{self.digest}"
        return self.tag_reference

    @property
    def canonical_repository(self) -> str:
        return canonicalize_repository(self.repository)

    @property
    def registry(self) -> str:
        return extract_registry(self.repository)


@dataclass
class ImageUse:
    reference: ImageReference
    locations: list[Location]
    value_kind: str
    source_key: str | None
    targets: list[EditTarget] = field(default_factory=list)

    @property
    def flux_managed(self) -> bool:
        return bool(self.targets) and all(t.flux_managed for t in self.targets)

    @property
    def has_separate_tag_and_digest(self) -> bool:
        return any(
            t.tag_line is not None and t.digest_line is not None
            for t in self.targets
        )


@dataclass(frozen=True)
class RepositoryOverride:
    file: str
    key: str
    repository: str
    tag: str | None = None


@dataclass(frozen=True)
class Config:
    overrides: list[RepositoryOverride] = field(default_factory=list)
    ignore_paths: list[str] = field(default_factory=list)
    ignore_registries: list[str] = field(default_factory=list)


class RegistryError(RuntimeError):
    def __init__(self, message: str, kind: str = "error") -> None:
        super().__init__(message)
        self.kind = kind


def canonicalize_repository(repository: str) -> str:
    """Normalize implicit Docker Hub names for cache deduplication and drift checks."""

    parts = repository.split("/")
    if len(parts) == 1:
        return f"docker.io/library/{parts[0]}"
    first = parts[0]
    if "." not in first and ":" not in first and first != "localhost":
        return f"docker.io/{repository}"
    return repository


def extract_registry(repository: str) -> str:
    return canonicalize_repository(repository).split("/", 1)[0]


def combine_registry_and_repository(registry: str | None, repository: str) -> str:
    if not registry:
        return repository
    reg = registry.strip().rstrip("/")
    repo = repository.strip().lstrip("/")
    if not reg:
        return repo
    if repo.startswith(f"{reg}/"):
        return repo
    return f"{reg}/{repo}"


def parse_reference(value: str) -> ImageReference | None:
    """Parse a Docker image reference.

    - `repo:tag@sha256:...` -> explicit tag + digest
    - `repo:tag` -> explicit tag, unpinned
    - `repo@sha256:...` -> digest-only (tag_omitted=True, tag="")
    - `repo` -> implicit `:latest`, unpinned (tag_omitted=True, tag="latest")
    """

    value = value.strip().strip("'\"").rstrip(",")
    if not value or value.startswith(("{{", "http://", "https://", "oci://", "ssh://")):
        return None

    match = IMAGE_RE.fullmatch(value)
    if not match:
        return None

    repository = match.group("repository")
    raw_tag = match.group("tag")
    digest = match.group("digest")
    if digest:
        digest = digest.lower()

    if "{{" in repository or (raw_tag and "{{" in raw_tag):
        return None

    # Reject bare filenames or non-image tokens accidentally matched (e.g. "true", "false").
    if raw_tag is None and digest is None and "/" not in repository:
        if repository.lower() in {"true", "false", "null", "none", "always", "ifnotpresent", "never"}:
            return None

    if raw_tag is None and digest is not None:
        return ImageReference(repository, "", digest, tag_omitted=True)
    if raw_tag is None:
        return ImageReference(repository, "latest", None, tag_omitted=True)
    return ImageReference(repository, raw_tag, digest, tag_omitted=False)


def normalize_digest(raw: str) -> tuple[str, bool]:
    """Return (`sha256:...`, is_bare_hex)."""

    cleaned = raw.strip().lower()
    if cleaned.startswith("sha256:"):
        return cleaned, False
    return f"sha256:{cleaned}", True


def is_ignored_path(relative_path: str, ignore_paths: list[str]) -> bool:
    if relative_path.endswith(".schema.json"):
        return True
    for pattern in ignore_paths:
        if fnmatch.fnmatch(relative_path, pattern) or relative_path == pattern:
            return True
    return False


def iter_manifest_files(
    root: Path,
    base_dir: Path | None = None,
    ignore_paths: list[str] | None = None,
) -> list[Path]:
    ignore_paths = ignore_paths or []
    if root.is_file():
        if root.suffix in {".yaml", ".yml", ".json"}:
            return [root]
        return []

    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in {".yaml", ".yml", ".json"}:
            continue
        if base_dir is not None:
            try:
                rel = path.relative_to(base_dir).as_posix()
            except ValueError:
                rel = path.as_posix()
        else:
            rel = path.as_posix()
        if is_ignored_path(rel, ignore_paths):
            continue
        files.append(path)
    return files


# Backwards-compatible alias.
def iter_yaml_files(root: Path) -> list[Path]:
    return [
        p
        for p in iter_manifest_files(root)
        if p.suffix in {".yaml", ".yml"}
    ]


def split_yaml_comment(line: str) -> tuple[str, str]:
    stripped = line.lstrip()
    if stripped.startswith("#"):
        return "", stripped[1:]
    match = INLINE_COMMENT_RE.match(line)
    if not match:
        return line, ""
    return match.group("body").rstrip(), match.group("comment") or ""


def effective_indent(indent: str, list_dash: str | None) -> int:
    return len(indent) + (len(list_dash) if list_dash else 0)


def yaml_key_path(line: str, stack: list[tuple[int, str]]) -> str | None:
    body, _ = split_yaml_comment(line)
    if not body.strip():
        return None
    match = KEY_RE.match(body)
    if match is None:
        return None

    indent = effective_indent(match.group("indent"), match.group("list_dash"))
    while stack and stack[-1][0] >= indent:
        stack.pop()
    stack.append((indent, match.group("key")))
    return ".".join(key for _, key in stack)


@dataclass
class _PendingBlock:
    indent: int
    registry: str | None = None
    registry_line: int | None = None
    repository: str | None = None
    repository_line: int | None = None
    tag: str | None = None
    tag_line: int | None = None
    tag_key_path: str | None = None
    tag_flux_managed: bool = False
    digest: str | None = None
    digest_raw: str | None = None
    digest_line: int | None = None
    digest_key: str | None = None
    digest_key_path: str | None = None
    digest_bare: bool = False
    digest_flux_managed: bool = False
    is_kustomize: bool = False


def _is_single_image_key(key: str) -> bool:
    if key in SINGLE_IMAGE_KEYS:
        return True
    return len(key) > 5 and key.endswith("Image") and key[0].islower()


def _format_display_path(path: Path, base_dir: Path | None) -> str:
    if base_dir is not None:
        try:
            return path.relative_to(base_dir).as_posix()
        except ValueError:
            pass
    return str(path)


def collect_images(
    root: Path,
    overrides: list[RepositoryOverride] | None = None,
    base_dir: Path | None = None,
    ignore_paths: list[str] | None = None,
) -> list[ImageUse]:
    found: dict[str, ImageUse] = {}
    overrides = overrides or []
    base_dir = base_dir or (root.parent if root.is_file() else root)
    ignore_paths = ignore_paths or []

    override_map = {(item.file, item.key): item for item in overrides}

    def add(
        value: str,
        path: Path,
        line_number: int,
        value_kind: str = "image",
        source_key: str | None = None,
        target: EditTarget | None = None,
    ) -> None:
        reference = parse_reference(value)
        if reference is None:
            return
        display_path = _format_display_path(path, base_dir)
        key = reference.full_reference
        use = found.setdefault(
            key, ImageUse(reference, [], value_kind, source_key)
        )
        location = Location(display_path, line_number)
        if location not in use.locations:
            use.locations.append(location)
        if target is not None and target not in use.targets:
            use.targets.append(target)

    def flush_block(block: _PendingBlock | None, path: Path, relative_path: str) -> None:
        if block is None:
            return

        display_path = _format_display_path(path, base_dir)
        override: RepositoryOverride | None = None
        if block.tag_key_path:
            override = override_map.get((relative_path, block.tag_key_path))
        if override is None and block.digest_key_path:
            override = override_map.get((relative_path, block.digest_key_path))

        repository: str | None = None
        if block.repository:
            repository = combine_registry_and_repository(block.registry, block.repository)
        elif override is not None:
            repository = override.repository
        elif (
            block.registry
            and "/" in block.registry
            and (block.tag or block.digest)
        ):
            # Charts like democratic-csi use `image.registry` as the full repository name.
            repository = block.registry

        if not repository:
            return

        tag = block.tag
        if not tag and override is not None and override.tag:
            tag = override.tag

        # Handle embedded digest inside tag (e.g. `tag: 1.2.3@sha256:...`).
        if tag and "@" in tag:
            ref_value = f"{repository}:{tag}"
            line_num = block.tag_line or block.repository_line or 1
            target = EditTarget(
                path=display_path,
                value_kind="tag",
                raw_value=tag,
                line=line_num,
                tag_line=block.tag_line,
                tag_raw=tag,
                source_key=block.tag_key_path,
                flux_managed=block.tag_flux_managed,
            )
            add(
                ref_value,
                path,
                line_num,
                value_kind="tag",
                source_key=block.tag_key_path,
                target=target,
            )
            return

        if block.digest is not None:
            if tag:
                ref_value = f"{repository}:{tag}@{block.digest}"
            else:
                ref_value = f"{repository}@{block.digest}"
            line_num = block.digest_line or block.tag_line or block.repository_line or 1
            flux_managed = block.digest_flux_managed or block.tag_flux_managed
            target = EditTarget(
                path=display_path,
                value_kind="digest",
                raw_value=block.digest_raw or block.digest,
                line=line_num,
                tag_line=block.tag_line,
                tag_raw=tag,
                digest_line=block.digest_line,
                digest_raw=block.digest_raw or block.digest,
                digest_key=block.digest_key or "digest",
                digest_bare=block.digest_bare,
                source_key=block.digest_key_path,
                flux_managed=flux_managed,
            )
            add(
                ref_value,
                path,
                line_num,
                value_kind="digest",
                source_key=block.digest_key_path,
                target=target,
            )
            return

        if tag:
            ref_value = f"{repository}:{tag}"
            line_num = block.tag_line or block.repository_line or 1
            target = EditTarget(
                path=display_path,
                value_kind="tag",
                raw_value=tag,
                line=line_num,
                tag_line=block.tag_line,
                tag_raw=tag,
                source_key=block.tag_key_path,
                flux_managed=block.tag_flux_managed,
            )
            add(
                ref_value,
                path,
                line_num,
                value_kind="tag",
                source_key=block.tag_key_path,
                target=target,
            )

    def scan_yaml_file(path: Path, relative_path: str) -> None:
        lines = path.read_text(encoding="utf-8").splitlines()
        display_path = _format_display_path(path, base_dir)
        key_stack: list[tuple[int, str]] = []
        pending: _PendingBlock | None = None
        current_kind: str | None = None
        pending_patch_image_indent: int | None = None

        for index, raw_line in enumerate(lines, start=1):
            stripped = raw_line.strip()
            if stripped == "---":
                flush_block(pending, path, relative_path)
                pending = None
                key_stack = []
                current_kind = None
                pending_patch_image_indent = None
                continue

            body, comment = split_yaml_comment(raw_line)
            if not body.strip():
                continue

            is_flux_managed = bool(FLUX_POLICY_RE.search(comment))
            kind_match = KIND_LINE_RE.match(body)
            if kind_match:
                current_kind = kind_match.group("kind")

            # Compute indent and update key stack.
            key_match = KEY_RE.match(body)
            line_indent = (
                effective_indent(key_match.group("indent"), key_match.group("list_dash"))
                if key_match
                else len(body) - len(body.lstrip())
            )
            is_new_list_item = bool(key_match and key_match.group("list_dash"))

            # Flush any pending structured block if we dedented, started a new list item,
            # or moved to a sibling key at a strictly lesser indent.
            if pending is not None and (
                line_indent < pending.indent
                or (line_indent == pending.indent and is_new_list_item)
            ):
                flush_block(pending, path, relative_path)
                pending = None

            if pending_patch_image_indent is not None and (
                line_indent < pending_patch_image_indent
                or (line_indent == pending_patch_image_indent and is_new_list_item)
            ):
                pending_patch_image_indent = None

            key_path = yaml_key_path(raw_line, key_stack)
            parent_key = key_stack[-2][1] if len(key_stack) >= 2 else None

            # Skip Flux ImageRepository spec.image (it declares a scanned repo, not a pin).
            if current_kind == "ImageRepository" and key_path == "spec.image":
                continue

            # JSON patch `path: .../image` followed by `value: <image>`
            if PATCH_IMAGE_PATH_RE.match(body):
                pending_patch_image_indent = line_indent
                continue

            if pending_patch_image_indent is not None and line_indent == pending_patch_image_indent:
                patch_val_match = PATCH_VALUE_LINE_RE.match(body)
                if patch_val_match:
                    val = patch_val_match.group("value")
                    add(
                        val,
                        path,
                        index,
                        value_kind="image",
                        source_key=key_path,
                        target=EditTarget(
                            path=display_path,
                            value_kind="image",
                            raw_value=val,
                            line=index,
                            source_key=key_path,
                            flux_managed=is_flux_managed,
                        ),
                    )
                    pending_patch_image_indent = None
                    continue

            # Single-line image fields: image:, imageName:, *Image:
            single_match = SINGLE_IMAGE_LINE_RE.match(body)
            if single_match:
                val = single_match.group("value")
                add(
                    val,
                    path,
                    index,
                    value_kind="image",
                    source_key=key_path,
                    target=EditTarget(
                        path=display_path,
                        value_kind="image",
                        raw_value=val,
                        line=index,
                        source_key=key_path,
                        flux_managed=is_flux_managed,
                    ),
                )
                continue

            # Kubernetes OCI image volume: `image:\n  reference: <ref>`
            if parent_key == "image":
                ref_match = REFERENCE_LINE_RE.match(body)
                if ref_match:
                    val = ref_match.group("value")
                    add(
                        val,
                        path,
                        index,
                        value_kind="image",
                        source_key=key_path,
                        target=EditTarget(
                            path=display_path,
                            value_kind="image",
                            raw_value=val,
                            line=index,
                            source_key=key_path,
                            flux_managed=is_flux_managed,
                        ),
                    )
                    continue

            # Kustomize `images:` entries (`name:` / `newName:` + `newTag:` + `digest:`)
            if current_kind == "Kustomization" and parent_key == "images":
                k_name_match = KUSTOMIZE_NAME_LINE_RE.match(body)
                if k_name_match:
                    k_key = k_name_match.group("key")
                    k_val = k_name_match.group("value")
                    if pending is None or pending.indent != line_indent or not pending.is_kustomize:
                        flush_block(pending, path, relative_path)
                        pending = _PendingBlock(indent=line_indent, is_kustomize=True)
                    if k_key == "newName" or pending.repository is None:
                        pending.repository = k_val
                        pending.repository_line = index
                    continue

            # Structured image block fields: registry:, repository:, tag:/newTag:, digest:/sha:
            reg_match = REGISTRY_LINE_RE.match(body)
            if reg_match and reg_match.group("value"):
                if pending is None or pending.indent != line_indent or pending.registry is not None:
                    flush_block(pending, path, relative_path)
                    pending = _PendingBlock(indent=line_indent)
                pending.registry = reg_match.group("value")
                pending.registry_line = index
                continue

            repo_match = REPOSITORY_LINE_RE.match(body)
            if repo_match:
                if pending is None or pending.indent != line_indent or pending.repository is not None:
                    flush_block(pending, path, relative_path)
                    pending = _PendingBlock(indent=line_indent)
                pending.repository = repo_match.group("value")
                pending.repository_line = index
                continue

            tag_match = TAG_LINE_RE.match(body)
            if tag_match:
                tag_val = tag_match.group("value")
                if pending is None or pending.indent != line_indent:
                    flush_block(pending, path, relative_path)
                    pending = _PendingBlock(indent=line_indent)
                if tag_val:
                    pending.tag = tag_val
                    pending.tag_line = index
                    pending.tag_key_path = key_path
                    pending.tag_flux_managed = is_flux_managed
                continue

            digest_match = DIGEST_LINE_RE.match(body)
            if digest_match:
                digest_raw = digest_match.group("value")
                normalized, is_bare = normalize_digest(digest_raw)
                if pending is None or pending.indent != line_indent:
                    flush_block(pending, path, relative_path)
                    pending = _PendingBlock(indent=line_indent)
                pending.digest = normalized
                pending.digest_raw = digest_raw
                pending.digest_line = index
                pending.digest_key = digest_match.group("key")
                pending.digest_key_path = key_path
                pending.digest_bare = is_bare
                pending.digest_flux_managed = is_flux_managed
                continue

        flush_block(pending, path, relative_path)

    def scan_json_file(path: Path, relative_path: str) -> None:
        text = path.read_text(encoding="utf-8")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return

        display_path = _format_display_path(path, base_dir)
        lines = text.splitlines()
        used_lines: dict[tuple[str, str], int] = {}

        def find_line(key_name: str, value: str, start_after: int = 0) -> int:
            needle = json.dumps(value)
            key_needle = f'"{key_name}"'
            cursor = max(start_after, used_lines.get((key_name, value), 0))
            for idx in range(cursor, len(lines)):
                if key_needle in lines[idx] and needle in lines[idx]:
                    used_lines[(key_name, value)] = idx + 1
                    return idx + 1
            for idx, line in enumerate(lines, start=1):
                if needle in line:
                    return idx
            return 1

        def walk(node: Any, key_path: list[str], in_kustomization: bool = False) -> None:
            if isinstance(node, list):
                for item in node:
                    walk(item, key_path, in_kustomization=in_kustomization)
                return

            if not isinstance(node, dict):
                return

            kind = node.get("kind")
            if kind == "ImageRepository":
                return
            is_kustomization = in_kustomization or kind == "Kustomization"

            # Structured image dict: {registry?, repository?, tag?, digest?|sha?}
            repo_val = node.get("repository") if isinstance(node.get("repository"), str) else None
            reg_val = node.get("registry") if isinstance(node.get("registry"), str) else None
            tag_val = node.get("tag") if isinstance(node.get("tag"), str) else None
            digest_key = "digest" if isinstance(node.get("digest"), str) else (
                "sha" if isinstance(node.get("sha"), str) else None
            )
            digest_val = node.get(digest_key) if digest_key else None
            if digest_val and not re.fullmatch(r"(?:sha256:)?[a-f0-9]{64}", digest_val, re.IGNORECASE):
                digest_val = None
                digest_key = None

            tag_key_path = ".".join([*key_path, "tag"])
            digest_key_path = ".".join([*key_path, digest_key]) if digest_key else None
            override = override_map.get((relative_path, tag_key_path))
            if override is None and digest_key_path:
                override = override_map.get((relative_path, digest_key_path))

            resolved_repo: str | None = None
            if repo_val:
                resolved_repo = combine_registry_and_repository(reg_val, repo_val)
            elif override is not None:
                resolved_repo = override.repository
            elif reg_val and "/" in reg_val and (tag_val or digest_val):
                resolved_repo = reg_val

            handled_structured = False
            if resolved_repo and (tag_val or digest_val):
                handled_structured = True
                eff_tag = tag_val or (override.tag if override else None)
                if eff_tag and "@" in eff_tag:
                    line_num = find_line("tag", eff_tag)
                    add(
                        f"{resolved_repo}:{eff_tag}",
                        path,
                        line_num,
                        value_kind="tag",
                        source_key=tag_key_path,
                        target=EditTarget(
                            path=display_path,
                            value_kind="tag",
                            raw_value=eff_tag,
                            line=line_num,
                            tag_line=line_num,
                            tag_raw=eff_tag,
                            source_key=tag_key_path,
                        ),
                    )
                elif digest_val:
                    norm_digest, is_bare = normalize_digest(digest_val)
                    t_line = find_line("tag", eff_tag) if eff_tag else None
                    d_line = find_line(digest_key or "digest", digest_val)
                    ref_str = (
                        f"{resolved_repo}:{eff_tag}@{norm_digest}"
                        if eff_tag
                        else f"{resolved_repo}@{norm_digest}"
                    )
                    add(
                        ref_str,
                        path,
                        d_line,
                        value_kind="digest",
                        source_key=digest_key_path,
                        target=EditTarget(
                            path=display_path,
                            value_kind="digest",
                            raw_value=digest_val,
                            line=d_line,
                            tag_line=t_line,
                            tag_raw=eff_tag,
                            digest_line=d_line,
                            digest_raw=digest_val,
                            digest_key=digest_key or "digest",
                            digest_bare=is_bare,
                            source_key=digest_key_path,
                        ),
                    )
                elif eff_tag:
                    line_num = find_line("tag", eff_tag)
                    add(
                        f"{resolved_repo}:{eff_tag}",
                        path,
                        line_num,
                        value_kind="tag",
                        source_key=tag_key_path,
                        target=EditTarget(
                            path=display_path,
                            value_kind="tag",
                            raw_value=eff_tag,
                            line=line_num,
                            tag_line=line_num,
                            tag_raw=eff_tag,
                            source_key=tag_key_path,
                        ),
                    )

            # Kustomize JSON images list
            if is_kustomization and isinstance(node.get("images"), list):
                for entry in node["images"]:
                    if not isinstance(entry, dict):
                        continue
                    k_repo = entry.get("newName") or entry.get("name")
                    k_tag = entry.get("newTag")
                    k_dig = entry.get("digest")
                    if not isinstance(k_repo, str):
                        continue
                    if isinstance(k_dig, str) and re.fullmatch(r"(?:sha256:)?[a-f0-9]{64}", k_dig, re.IGNORECASE):
                        norm_d, is_bare = normalize_digest(k_dig)
                        t_line = find_line("newTag", k_tag) if isinstance(k_tag, str) and k_tag else None
                        d_line = find_line("digest", k_dig)
                        ref_str = f"{k_repo}:{k_tag}@{norm_d}" if k_tag else f"{k_repo}@{norm_d}"
                        add(
                            ref_str,
                            path,
                            d_line,
                            value_kind="digest",
                            source_key="images.digest",
                            target=EditTarget(
                                path=display_path,
                                value_kind="digest",
                                raw_value=k_dig,
                                line=d_line,
                                tag_line=t_line,
                                tag_raw=k_tag if isinstance(k_tag, str) else None,
                                digest_line=d_line,
                                digest_raw=k_dig,
                                digest_key="digest",
                                digest_bare=is_bare,
                                source_key="images.digest",
                            ),
                        )
                    elif isinstance(k_tag, str) and k_tag:
                        t_line = find_line("newTag", k_tag)
                        add(
                            f"{k_repo}:{k_tag}",
                            path,
                            t_line,
                            value_kind="tag",
                            source_key="images.newTag",
                            target=EditTarget(
                                path=display_path,
                                value_kind="tag",
                                raw_value=k_tag,
                                line=t_line,
                                tag_line=t_line,
                                tag_raw=k_tag,
                                source_key="images.newTag",
                            ),
                        )

            for key, value in node.items():
                if handled_structured and key in {"registry", "repository", "tag", "digest", "sha"}:
                    continue
                if is_kustomization and key == "images":
                    continue
                child_path = [*key_path, key]
                if isinstance(value, str):
                    if _is_single_image_key(key) or (key == "reference" and key_path and key_path[-1] == "image"):
                        line_num = find_line(key, value)
                        add(
                            value,
                            path,
                            line_num,
                            value_kind="image",
                            source_key=".".join(child_path),
                            target=EditTarget(
                                path=display_path,
                                value_kind="image",
                                raw_value=value,
                                line=line_num,
                                source_key=".".join(child_path),
                            ),
                        )
                elif isinstance(value, (dict, list)):
                    walk(value, child_path, in_kustomization=is_kustomization)

        walk(data, [])

    for path in iter_manifest_files(root, base_dir=base_dir, ignore_paths=ignore_paths):
        relative_path = _format_display_path(path, base_dir)
        if path.suffix == ".json":
            scan_json_file(path, relative_path)
        else:
            scan_yaml_file(path, relative_path)

    return sorted(found.values(), key=lambda use: use.reference.full_reference)


def load_config(path: Path) -> Config:
    if not path.is_file():
        raise RuntimeError(f"override file does not exist: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("overrides", [])
        overrides = [
            RepositoryOverride(
                file=str(entry["file"]),
                key=str(entry["key"]),
                repository=str(entry["repository"]),
                tag=str(entry["tag"]) if entry.get("tag") else None,
            )
            for entry in entries
        ]
        ignore_paths = [str(item) for item in data.get("ignore_paths", [])]
        ignore_registries = [str(item) for item in data.get("ignore_registries", [])]
        return Config(
            overrides=overrides,
            ignore_paths=ignore_paths,
            ignore_registries=ignore_registries,
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise RuntimeError(f"invalid override file: {path}: {error}") from error


def load_overrides(path: Path) -> list[RepositoryOverride]:
    """Backwards-compatible loader returning only RepositoryOverride entries."""

    return load_config(path).overrides


def classify_registry_error(message: str) -> str:
    lower = message.lower()
    if any(
        token in lower
        for token in ("unauthorized", "authentication required", "denied", "401", "403", "forbidden")
    ):
        return "auth_required"
    if any(
        token in lower
        for token in ("manifest unknown", "name_unknown", "not found", "404", "no such tag")
    ):
        return "not_found"
    if "timed out" in lower or "timeout" in lower:
        return "timeout"
    if any(
        token in lower
        for token in ("connection refused", "no such host", "i/o timeout", "dial tcp", "tls", "eof")
    ):
        return "network"
    return "error"


def _extract_crane_error(stderr: str, stdout: str, returncode: int) -> str:
    raw = stderr.strip() or stdout.strip()
    if not raw:
        return f"exit status {returncode}"
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    for line in reversed(lines):
        if line.startswith("Error:"):
            return line
    return lines[-1]


class Crane:
    def __init__(self, executable: str, timeout: float = 30.0) -> None:
        self.executable = executable
        self.timeout = timeout
        self._guard = threading.Lock()
        self._tag_locks: dict[str, threading.Lock] = {}
        self._digest_locks: dict[str, threading.Lock] = {}
        self._tag_cache: dict[str, list[str] | RegistryError] = {}
        self._digest_cache: dict[str, str | RegistryError] = {}

    def run(self, *arguments: str) -> str:
        try:
            result = subprocess.run(
                [self.executable, *arguments],
                check=False,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as error:
            raise RegistryError(
                f"crane {' '.join(arguments)} timed out after {self.timeout:.0f}s",
                kind="timeout",
            ) from error
        if result.returncode != 0:
            message = _extract_crane_error(result.stderr, result.stdout, result.returncode)
            raise RegistryError(message, kind=classify_registry_error(message))
        return result.stdout.strip()

    def _get_lock(self, table: dict[str, threading.Lock], key: str) -> threading.Lock:
        with self._guard:
            lock = table.get(key)
            if lock is None:
                lock = threading.Lock()
                table[key] = lock
            return lock

    def tags(self, repository: str) -> list[str]:
        cache_key = canonicalize_repository(repository)
        lock = self._get_lock(self._tag_locks, cache_key)
        with lock:
            cached = self._tag_cache.get(cache_key)
            if cached is not None:
                if isinstance(cached, RegistryError):
                    raise cached
                return cached
            try:
                value = [tag for tag in self.run("ls", repository).splitlines() if tag]
            except RegistryError as error:
                self._tag_cache[cache_key] = error
                raise
            self._tag_cache[cache_key] = value
            return value

    def digest(self, reference: str) -> str:
        if ":" in reference.rsplit("/", 1)[-1]:
            repo_part, tag_part = reference.rsplit(":", 1)
            cache_key = f"{canonicalize_repository(repo_part)}:{tag_part}"
        else:
            cache_key = canonicalize_repository(reference)
        lock = self._get_lock(self._digest_locks, cache_key)
        with lock:
            cached = self._digest_cache.get(cache_key)
            if cached is not None:
                if isinstance(cached, RegistryError):
                    raise cached
                return cached
            try:
                value = self.run("digest", reference)
            except RegistryError as error:
                self._digest_cache[cache_key] = error
                raise
            self._digest_cache[cache_key] = value
            return value


@dataclass(frozen=True)
class ParsedVersion:
    prefix: str
    numbers: tuple[int, ...]
    suffix_stem: str
    suffix_rev: int | None
    raw_suffix: str
    is_prerelease: bool

    @property
    def precision(self) -> int:
        return len(self.numbers)

    @property
    def major(self) -> int:
        return self.numbers[0]

    @property
    def minor(self) -> int:
        return self.numbers[1] if len(self.numbers) > 1 else 0

    @property
    def patch(self) -> int:
        return self.numbers[2] if len(self.numbers) > 2 else 0

    @property
    def sort_key(self) -> tuple[tuple[int, ...], int]:
        return (self.numbers, self.suffix_rev if self.suffix_rev is not None else -1)


def parse_version(tag: str) -> ParsedVersion | None:
    """Parse 1-to-4 component version tags with optional variant or numeric revision suffixes.

    Examples:
    - `1.2.3`, `v3.8.0` -> precision 3, suffix ""
    - `16.16`, `8.0`, `18.6-system-trixie` -> precision 2
    - `19-alpine` -> precision 1, suffix "-alpine"
    - `7.0.3.10918-ls329` -> precision 4, suffix_stem "-ls", suffix_rev 329
    - `2026.17.0-1` -> precision 3, suffix_stem "-", suffix_rev 1
    """

    if not tag or HEX_SHA_TAG_RE.fullmatch(tag):
        return None
    match = VERSION_RE.fullmatch(tag)
    if not match:
        return None

    nums = tuple(int(part) for part in match.group("numbers").split("."))
    # Avoid treating bare 6+ digit integers (like dates/commits) as semver major versions
    # unless they have dots (e.g. CalVer 2026.17.0 is fine).
    if len(nums) == 1 and nums[0] >= 10000:
        return None

    raw_suffix = match.group("suffix") or ""
    is_prerelease = bool(raw_suffix and PRERELEASE_RE.search(raw_suffix))

    # Detect numeric revision suffix like `-ls329` or `-1` while keeping variant suffixes
    # like `-alpine3.25` (contains a dot -> distro version, NOT a build revision!) intact.
    suffix_stem = raw_suffix
    suffix_rev: int | None = None
    if raw_suffix and "." not in raw_suffix and not is_prerelease:
        num_suffix = NUMERIC_SUFFIX_RE.fullmatch(raw_suffix)
        if num_suffix:
            suffix_stem = num_suffix.group("stem")
            suffix_rev = int(num_suffix.group("rev"))

    return ParsedVersion(
        prefix=match.group("prefix"),
        numbers=nums,
        suffix_stem=suffix_stem,
        suffix_rev=suffix_rev,
        raw_suffix=raw_suffix,
        is_prerelease=is_prerelease,
    )


def semver_parts(tag: str) -> tuple[str, int, int, int, str] | None:
    """Backwards-compatible helper returning (prefix, major, minor, patch, suffix)."""

    parsed = parse_version(tag)
    if parsed is None:
        return None
    return (parsed.prefix, parsed.major, parsed.minor, parsed.patch, parsed.raw_suffix)


def _is_compatible_version(
    current: ParsedVersion,
    candidate: ParsedVersion,
    allow_major: bool,
) -> bool:
    if candidate.prefix != current.prefix:
        return False
    if candidate.precision != current.precision:
        return False
    if candidate.is_prerelease != current.is_prerelease:
        return False
    if current.is_prerelease and candidate.raw_suffix != current.raw_suffix:
        return False
    if candidate.suffix_stem != current.suffix_stem:
        return False
    if (candidate.suffix_rev is None) != (current.suffix_rev is None):
        return False
    if not allow_major and candidate.major != current.major:
        return False
    return True


def choose_tag(current_tag: str, tags: list[str], allow_major: bool) -> str:
    current = parse_version(current_tag)
    if current is None:
        return current_tag

    candidates: list[tuple[tuple[tuple[int, ...], int], str]] = []
    for tag in tags:
        parsed = parse_version(tag)
        if parsed is None or not _is_compatible_version(current, parsed, allow_major):
            continue
        if parsed.sort_key < current.sort_key:
            continue
        candidates.append((parsed.sort_key, tag))

    if not candidates:
        return current_tag
    return max(candidates, key=lambda item: item[0])[1]


def classify_update_type(
    current_tag: str,
    selected_tag: str,
    current_digest: str | None,
    selected_digest: str,
) -> str:
    if current_digest is None:
        return "unpinned"
    if selected_tag == current_tag:
        return "digest" if selected_digest != current_digest else "current"

    cur = parse_version(current_tag)
    nxt = parse_version(selected_tag)
    if cur is None or nxt is None:
        return "tag"
    if nxt.major != cur.major:
        return "major"
    if nxt.minor != cur.minor:
        return "minor"
    return "patch"


def _build_replacements(
    use: ImageUse,
    selected_tag: str,
    selected_digest: str,
) -> tuple[str, dict[str, str]]:
    selected_reference = f"{use.reference.repository}:{selected_tag}"
    if use.has_separate_tag_and_digest:
        digest_key = next(
            (t.digest_key for t in use.targets if t.digest_key),
            "digest",
        )
        digest_bare = any(t.digest_bare for t in use.targets)
        digest_val = (
            selected_digest.removeprefix("sha256:") if digest_bare else selected_digest
        )
        return (
            f"tag: {selected_tag}, {digest_key}: {digest_val}",
            {"tag": selected_tag, digest_key: digest_val},
        )
    if use.value_kind == "tag":
        val = f"{selected_tag}@{selected_digest}"
        return val, {"tag": val}
    if use.value_kind == "digest":
        digest_bare = any(t.digest_bare for t in use.targets)
        digest_val = (
            selected_digest.removeprefix("sha256:") if digest_bare else selected_digest
        )
        return digest_val, {"digest": digest_val}
    val = f"{selected_reference}@{selected_digest}"
    return val, {"image": val}


def check_image(use: ImageUse, crane: Any, allow_major: bool) -> dict[str, object]:
    reference = use.reference
    locations = [f"{location.path}:{location.line}" for location in use.locations]

    # Digest-only pin without a tag (e.g. `repo@sha256:...` or `repository:` + `digest:` only).
    if reference.is_digest_only:
        latest_digest: str | None = None
        try:
            latest_digest = crane.digest(f"{reference.repository}:latest")
        except RuntimeError:
            latest_digest = None

        if latest_digest and latest_digest == reference.digest:
            return {
                "status": "current",
                "update_type": "current",
                "reason": "digest-only pin matches :latest",
                "repository": reference.repository,
                "canonical_repository": reference.canonical_repository,
                "registry": reference.registry,
                "current": reference.full_reference,
                "current_tag": None,
                "current_digest": reference.digest,
                "latest": f"{reference.repository}:latest@{latest_digest}",
                "latest_tag": "latest",
                "latest_digest": latest_digest,
                "available_major_tag": None,
                "replacement": reference.digest,
                "replacements": {},
                "source_key": use.source_key,
                "flux_managed": use.flux_managed,
                "locations": locations,
            }

        return {
            "status": "untracked",
            "update_type": "untracked",
            "reason": "pinned by digest without a tag; add a tag (repo:tag@sha256:...) to track updates",
            "repository": reference.repository,
            "canonical_repository": reference.canonical_repository,
            "registry": reference.registry,
            "current": reference.full_reference,
            "current_tag": None,
            "current_digest": reference.digest,
            "latest": reference.full_reference,
            "latest_tag": None,
            "latest_digest": reference.digest,
            "available_major_tag": None,
            "replacement": None,
            "replacements": {},
            "source_key": use.source_key,
            "flux_managed": use.flux_managed,
            "locations": locations,
        }

    # Only call `crane ls` when the current tag is a parseable version.
    parsed_current = parse_version(reference.tag)
    available_major_tag: str | None = None
    if parsed_current is not None:
        tags = crane.tags(reference.repository)
        selected_tag = choose_tag(reference.tag, tags, allow_major)
        if not allow_major:
            major_candidate = choose_tag(reference.tag, tags, allow_major=True)
            if major_candidate != selected_tag:
                available_major_tag = major_candidate
    else:
        selected_tag = reference.tag

    selected_reference = f"{reference.repository}:{selected_tag}"
    selected_digest = crane.digest(selected_reference)
    current_digest = reference.digest
    update_type = classify_update_type(
        reference.tag, selected_tag, current_digest, selected_digest
    )

    if current_digest is None:
        status = "outdated"
        if selected_tag != reference.tag:
            reason = f"image is not pinned by digest and newer {update_type} tag is available"
        else:
            reason = "image is not pinned by digest"
    elif selected_tag != reference.tag:
        status = "outdated"
        reason = f"newer {update_type} tag is available ({reference.tag} -> {selected_tag})"
    elif selected_digest != current_digest:
        status = "outdated"
        reason = f"tag {reference.tag} points to a newer digest"
    else:
        status = "current"
        reason = "tag and digest match the registry"

    replacement, replacements = _build_replacements(use, selected_tag, selected_digest)

    return {
        "status": status,
        "update_type": update_type,
        "reason": reason,
        "repository": reference.repository,
        "canonical_repository": reference.canonical_repository,
        "registry": reference.registry,
        "current": reference.full_reference,
        "current_tag": reference.tag,
        "current_digest": current_digest,
        "latest": f"{selected_reference}@{selected_digest}",
        "latest_tag": selected_tag,
        "latest_digest": selected_digest,
        "available_major_tag": available_major_tag,
        "replacement": replacement,
        "replacements": replacements,
        "source_key": use.source_key,
        "flux_managed": use.flux_managed,
        "locations": locations,
    }


def detect_drift(uses: list[ImageUse]) -> list[dict[str, object]]:
    """Find repositories referenced with conflicting tags or digests across manifests."""

    by_repo: dict[str, list[ImageUse]] = {}
    for use in uses:
        by_repo.setdefault(use.reference.canonical_repository, []).append(use)

    drift: list[dict[str, object]] = []
    for canonical_repo, repo_uses in sorted(by_repo.items()):
        if len(repo_uses) <= 1:
            continue
        variants = []
        distinct_pins: set[tuple[str, str | None]] = set()
        for use in repo_uses:
            distinct_pins.add((use.reference.tag, use.reference.digest))
            variants.append(
                {
                    "reference": use.reference.full_reference,
                    "tag": use.reference.tag or None,
                    "digest": use.reference.digest,
                    "locations": [f"{loc.path}:{loc.line}" for loc in use.locations],
                }
            )
        if len(distinct_pins) > 1:
            drift.append(
                {
                    "repository": canonical_repo,
                    "variants": variants,
                }
            )
    return drift


def _replace_once_preserving_syntax(line: str, old: str, new: str) -> str:
    if old == new or old not in line:
        return line
    return line.replace(old, new, 1)


def compute_file_updates(
    uses_and_results: list[tuple[ImageUse, dict[str, object]]],
    repo_root: Path,
    include_flux_managed: bool = False,
) -> tuple[dict[Path, tuple[str, str]], list[str]]:
    """Compute new file contents for outdated images without writing to disk."""

    edits_by_file: dict[Path, list[tuple[int, str, str]]] = {}
    skipped_notes: list[str] = []

    for use, result in uses_and_results:
        if result["status"] != "outdated":
            continue
        latest_tag = str(result["latest_tag"])
        latest_digest = str(result["latest_digest"])

        for target in use.targets:
            if target.flux_managed and not include_flux_managed:
                skipped_notes.append(
                    f"skipped Flux-managed {use.reference.full_reference} at {target.path}:{target.line}"
                )
                continue

            file_path = Path(target.path)
            if not file_path.is_absolute():
                file_path = repo_root / file_path

            if target.tag_line is not None and target.digest_line is not None:
                if target.tag_raw and target.tag_raw != latest_tag:
                    edits_by_file.setdefault(file_path, []).append(
                        (target.tag_line, target.tag_raw, latest_tag)
                    )
                new_digest = (
                    latest_digest.removeprefix("sha256:")
                    if target.digest_bare
                    else latest_digest
                )
                if target.digest_raw and target.digest_raw != new_digest:
                    edits_by_file.setdefault(file_path, []).append(
                        (target.digest_line, target.digest_raw, new_digest)
                    )
            elif target.value_kind == "tag":
                new_val = f"{latest_tag}@{latest_digest}"
                if target.raw_value != new_val:
                    edits_by_file.setdefault(file_path, []).append(
                        (target.line, target.raw_value, new_val)
                    )
            elif target.value_kind == "digest":
                new_digest = (
                    latest_digest.removeprefix("sha256:")
                    if target.digest_bare
                    else latest_digest
                )
                if target.raw_value != new_digest:
                    edits_by_file.setdefault(file_path, []).append(
                        (target.line, target.raw_value, new_digest)
                    )
            else:
                new_val = f"{use.reference.repository}:{latest_tag}@{latest_digest}"
                if target.raw_value != new_val:
                    edits_by_file.setdefault(file_path, []).append(
                        (target.line, target.raw_value, new_val)
                    )

    changed_files: dict[Path, tuple[str, str]] = {}
    for file_path, line_edits in sorted(edits_by_file.items()):
        original = file_path.read_text(encoding="utf-8")
        lines = original.splitlines(keepends=True)
        for line_num, old_val, new_val in line_edits:
            idx = line_num - 1
            if 0 <= idx < len(lines):
                lines[idx] = _replace_once_preserving_syntax(lines[idx], old_val, new_val)
        updated = "".join(lines)
        if updated != original:
            changed_files[file_path] = (original, updated)

    return changed_files, skipped_notes


def render_unified_diff(
    changed_files: dict[Path, tuple[str, str]],
    repo_root: Path,
) -> str:
    chunks: list[str] = []
    for file_path, (original, updated) in changed_files.items():
        rel = _format_display_path(file_path, repo_root)
        diff = difflib.unified_diff(
            original.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
        )
        chunks.append("".join(diff))
    return "".join(chunks)


def short_digest(digest: str | None) -> str:
    if not digest:
        return "none"
    raw = digest.removeprefix("sha256:")
    return f"sha256:{raw[:12]}"


class _Palette:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def red(self, text: str) -> str:
        return self.wrap("31", text)

    def green(self, text: str) -> str:
        return self.wrap("32", text)

    def yellow(self, text: str) -> str:
        return self.wrap("33", text)

    def cyan(self, text: str) -> str:
        return self.wrap("36", text)

    def magenta(self, text: str) -> str:
        return self.wrap("35", text)

    def dim(self, text: str) -> str:
        return self.wrap("2", text)

    def bold(self, text: str) -> str:
        return self.wrap("1", text)


def _status_badge(result: dict[str, object], palette: _Palette) -> str:
    status = str(result["status"])
    update_type = str(result.get("update_type", status))
    if status == "current":
        return palette.green("[current]")
    if status == "untracked":
        return palette.magenta("[untracked]")
    if update_type == "unpinned":
        return palette.red("[unpinned]")
    if update_type == "major":
        return palette.red("[outdated:major]")
    if update_type == "minor":
        return palette.yellow("[outdated:minor]")
    if update_type == "patch":
        return palette.cyan("[outdated:patch]")
    if update_type == "digest":
        return palette.yellow("[outdated:digest]")
    return palette.yellow(f"[{status}]")


def format_text_report(
    results: list[dict[str, object]],
    errors: list[dict[str, object]],
    drift: list[dict[str, object]],
    summary: dict[str, object],
    show_all: bool,
    palette: _Palette,
) -> tuple[str, str]:
    out_lines: list[str] = []
    err_lines: list[str] = []

    shown = [
        r for r in results if show_all or r["status"] in {"outdated", "untracked"}
    ]

    for result in shown:
        badge = _status_badge(result, palette)
        flux_note = " (Flux-managed)" if result.get("flux_managed") else ""
        out_lines.append(f"{badge} {result['current']}{flux_note}")
        if result["status"] == "outdated":
            out_lines.append(f"  latest image: {result['latest']}")
            if result.get("replacement"):
                out_lines.append(f"  replacement value: {result['replacement']}")
        elif result["status"] == "current" and show_all:
            out_lines.append(f"  latest image: {result['latest']}")
        out_lines.append(f"  reason: {result['reason']}")
        if result.get("available_major_tag"):
            out_lines.append(
                palette.dim(
                    f"  newer major available: {result['available_major_tag']} (use --allow-major)"
                )
            )
        if result.get("source_key"):
            out_lines.append(f"  source key: {result['source_key']}")
        locations = result["locations"]
        assert isinstance(locations, list)
        out_lines.append(f"  used at: {', '.join(locations)}")

    if drift:
        if out_lines:
            out_lines.append("")
        out_lines.append(palette.bold(f"Version/digest drift across manifests ({len(drift)}):"))
        for item in drift:
            out_lines.append(f"  - {item['repository']}")
            variants = item["variants"]
            assert isinstance(variants, list)
            for variant in variants:
                tag_str = variant["tag"] or "<no-tag>"
                dig_str = short_digest(variant["digest"])
                locs = ", ".join(variant["locations"])
                out_lines.append(f"      {tag_str} ({dig_str}) @ {locs}")

    for error in errors:
        kind = error.get("error_kind", "error")
        err_lines.append(
            f"{palette.red(f'[error:{kind}]')} {error['current']}: {error['error']}"
        )
        locations = error["locations"]
        assert isinstance(locations, list)
        err_lines.append(f"  used at: {', '.join(locations)}")

    # Summary footer
    by_type = summary.get("by_update_type", {})
    assert isinstance(by_type, dict)
    breakdown = ", ".join(f"{k}: {v}" for k, v in by_type.items() if v)
    outdated_str = f"{summary['outdated']} outdated" + (f" ({breakdown})" if breakdown else "")
    parts = [
        f"Checked {summary['total']} images",
        f"{summary['current']} current",
        outdated_str,
    ]
    if summary.get("untracked"):
        parts.append(f"{summary['untracked']} untracked")
    if summary.get("errors"):
        parts.append(f"{summary['errors']} errors")
    if summary.get("skipped"):
        parts.append(f"{summary['skipped']} skipped")
    if summary.get("drift_groups"):
        parts.append(f"{summary['drift_groups']} drift")
    duration = summary.get("duration_seconds")
    timing = f" in {duration:.2f}s" if isinstance(duration, (int, float)) else ""
    if out_lines:
        out_lines.append("")
    out_lines.append(palette.bold("Summary: ") + ", ".join(parts) + timing)

    return "\n".join(out_lines), "\n".join(err_lines)


def format_table_report(
    results: list[dict[str, object]],
    errors: list[dict[str, object]],
    drift: list[dict[str, object]],
    summary: dict[str, object],
    show_all: bool,
) -> str:
    rows: list[tuple[str, str, str, str, str]] = []
    for r in results:
        if not show_all and r["status"] not in {"outdated", "untracked"}:
            continue
        status = (
            f"{r['status']}:{r['update_type']}"
            if r["status"] == "outdated"
            else str(r["status"])
        )
        cur_tag = str(r.get("current_tag") or "<no-tag>")
        cur_dig = short_digest(r.get("current_digest"))  # type: ignore[arg-type]
        cur_cell = f"{cur_tag} ({cur_dig})"
        if r["status"] == "outdated":
            nxt_tag = str(r.get("latest_tag") or "")
            nxt_dig = short_digest(r.get("latest_digest"))  # type: ignore[arg-type]
            nxt_cell = f"{nxt_tag} ({nxt_dig})"
            if r.get("available_major_tag"):
                nxt_cell += f" [major:{r['available_major_tag']}]"
        elif r.get("available_major_tag"):
            nxt_cell = f"major: {r['available_major_tag']}"
        else:
            nxt_cell = "-"
        locs = r["locations"]
        assert isinstance(locs, list)
        loc_cell = locs[0] + (f" (+{len(locs) - 1})" if len(locs) > 1 else "")
        rows.append((status, str(r["repository"]), cur_cell, nxt_cell, loc_cell))

    for e in errors:
        locs = e["locations"]
        assert isinstance(locs, list)
        loc_cell = locs[0] + (f" (+{len(locs) - 1})" if len(locs) > 1 else "")
        repo_cell = str(e.get("repository") or e["current"])
        cur_tag = str(e.get("current_tag") or "-")
        err_msg = str(e["error"])
        if len(err_msg) > 64:
            err_msg = err_msg[:61] + "..."
        rows.append((f"error:{e.get('error_kind', 'error')}", repo_cell, cur_tag, err_msg, loc_cell))

    headers = ("STATUS", "IMAGE", "CURRENT", "AVAILABLE", "LOCATION")
    widths = [
        max(len(headers[i]), *(len(row[i]) for row in rows)) if rows else len(headers[i])
        for i in range(len(headers))
    ]

    lines = [
        "  ".join(headers[i].ljust(widths[i]) for i in range(len(headers))),
        "  ".join("-" * widths[i] for i in range(len(headers))),
    ]
    for row in rows:
        lines.append("  ".join(row[i].ljust(widths[i]) for i in range(len(headers))))

    if drift:
        lines.append("")
        lines.append(f"Drift detected in {len(drift)} repositories: " + ", ".join(str(d["repository"]) for d in drift))

    lines.append("")
    lines.append(
        f"Total: {summary['total']} | Current: {summary['current']} | "
        f"Outdated: {summary['outdated']} | Untracked: {summary['untracked']} | "
        f"Errors: {summary['errors']} | Drift: {summary['drift_groups']} "
        f"({summary['duration_seconds']:.2f}s)"
    )
    return "\n".join(lines)


def format_markdown_report(
    results: list[dict[str, object]],
    errors: list[dict[str, object]],
    drift: list[dict[str, object]],
    summary: dict[str, object],
    show_all: bool,
) -> str:
    lines: list[str] = ["## Container Image Update Report", ""]
    lines.append(
        f"- **Checked:** {summary['total']} | "
        f"**Current:** {summary['current']} | "
        f"**Outdated:** {summary['outdated']} | "
        f"**Untracked:** {summary['untracked']} | "
        f"**Errors:** {summary['errors']} | "
        f"**Drift:** {summary['drift_groups']}"
    )
    lines.append("")

    shown = [r for r in results if show_all or r["status"] in {"outdated", "untracked"}]
    if shown:
        lines.append("| Status | Image | Current | Latest | Locations |")
        lines.append("| --- | --- | --- | --- | --- |")
        for r in shown:
            status = (
                f"`{r['update_type']}`"
                if r["status"] == "outdated"
                else f"`{r['status']}`"
            )
            cur = f"`{r.get('current_tag') or '<no-tag>'}` (`{short_digest(r.get('current_digest'))}`)"  # type: ignore[arg-type]
            if r["status"] == "outdated":
                nxt = f"`{r['latest_tag']}` (`{short_digest(r.get('latest_digest'))}`)"  # type: ignore[arg-type]
            else:
                nxt = "-"
            if r.get("available_major_tag"):
                nxt += f" (major `{r['available_major_tag']}`)"
            locs = ", ".join(f"`{loc}`" for loc in r["locations"])  # type: ignore[union-attr]
            lines.append(f"| {status} | `{r['repository']}` | {cur} | {nxt} | {locs} |")
        lines.append("")

    if drift:
        lines.append("### Cross-Manifest Drift")
        lines.append("")
        for item in drift:
            lines.append(f"- **`{item['repository']}`**")
            for variant in item["variants"]:  # type: ignore[union-attr]
                locs = ", ".join(f"`{loc}`" for loc in variant["locations"])
                lines.append(
                    f"  - `{variant['tag'] or '<no-tag>'}` (`{short_digest(variant['digest'])}`) at {locs}"
                )
        lines.append("")

    if errors:
        lines.append("### Registry Errors")
        lines.append("")
        for e in errors:
            locs = ", ".join(f"`{loc}`" for loc in e["locations"])  # type: ignore[union-attr]
            lines.append(f"- `{e['current']}` (`{e.get('error_kind', 'error')}`): {e['error']} ({locs})")
        lines.append("")

    return "\n".join(lines).rstrip()


def _matches_any(patterns: list[str], use: ImageUse) -> bool:
    haystacks = [
        use.reference.full_reference,
        use.reference.canonical_repository,
        *[loc.path for loc in use.locations],
    ]
    for pattern in patterns:
        regex = re.compile(pattern, re.IGNORECASE)
        if any(regex.search(text) for text in haystacks):
            return True
    return False


def build_offline_result(use: ImageUse) -> dict[str, object]:
    ref = use.reference
    locations = [f"{loc.path}:{loc.line}" for loc in use.locations]
    if ref.is_digest_only:
        status = "untracked"
        update_type = "untracked"
        reason = "pinned by digest without a tag (offline check)"
    elif ref.digest is None:
        status = "outdated"
        update_type = "unpinned"
        reason = "image is not pinned by digest (offline check)"
    else:
        status = "current"
        update_type = "current"
        reason = "pinned by tag and digest (offline check; registry not queried)"

    return {
        "status": status,
        "update_type": update_type,
        "reason": reason,
        "repository": ref.repository,
        "canonical_repository": ref.canonical_repository,
        "registry": ref.registry,
        "current": ref.full_reference,
        "current_tag": None if ref.is_digest_only else ref.tag,
        "current_digest": ref.digest,
        "latest": ref.full_reference,
        "latest_tag": None if ref.is_digest_only else ref.tag,
        "latest_digest": ref.digest,
        "available_major_tag": None,
        "replacement": None,
        "replacements": {},
        "source_key": use.source_key,
        "flux_managed": use.flux_managed,
        "locations": locations,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Check container image references across Kubernetes YAML and JSON manifests "
            "for newer tags, digest updates, unpinned images, and cross-manifest drift."
        )
    )
    parser.add_argument(
        "--path",
        type=Path,
        action="append",
        dest="paths",
        help="File or directory to scan; repeatable (default: kubernetes).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Show current images as well as outdated and untracked images.",
    )
    parser.add_argument(
        "--allow-major",
        action="store_true",
        help="Consider newer major versions for versioned tags.",
    )
    parser.add_argument(
        "--format",
        choices=("text", "table", "markdown", "json"),
        default="text",
        help="Output format (default: text).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Shortcut for --format json.",
    )
    parser.add_argument(
        "--filter",
        action="append",
        default=[],
        metavar="REGEX",
        help="Only check images whose reference or file path matches REGEX (repeatable).",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="REGEX",
        help="Skip images whose reference or file path matches REGEX (repeatable).",
    )
    parser.add_argument(
        "--ignore-registry",
        action="append",
        default=[],
        metavar="HOST",
        help="Skip images hosted on registry HOST (repeatable, e.g. harbor.home.tom-mendy.com).",
    )
    parser.add_argument(
        "--only-update-type",
        action="append",
        choices=PRUNE_UPDATE_TYPES,
        default=[],
        help="Restrict outdated results and --diff/--apply edits to specific update types.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Inspect manifests locally without querying registries (flags unpinned images and drift).",
    )
    parser.add_argument(
        "--diff",
        action="store_true",
        help="Show a unified diff of updates without editing files.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply outdated image updates in place (skips Flux-managed lines unless --include-flux-managed).",
    )
    parser.add_argument(
        "--include-flux-managed",
        action="store_true",
        help="Allow --diff and --apply to modify lines annotated with Flux $imagepolicy comments.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=8,
        help="Maximum concurrent registry queries (default: 8).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Per-crane-command timeout in seconds (default: 30).",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color output.",
    )
    parser.add_argument(
        "--crane",
        default=shutil.which("crane") or "/tmp/crane",
        help="Path to the crane executable (default: crane or /tmp/crane).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).with_name("image-update-overrides.json"),
        help="Repository override and ignore configuration file.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    started = time.monotonic()
    args = build_parser().parse_args(argv)
    output_format = "json" if args.json else args.format

    if args.workers < 1:
        print("error: --workers must be >= 1", file=sys.stderr)
        return 2
    if args.apply and args.offline:
        print("error: --apply cannot be used with --offline", file=sys.stderr)
        return 2

    scan_paths = args.paths or [Path("kubernetes")]
    resolved_paths: list[Path] = []
    for raw_path in scan_paths:
        resolved = raw_path.resolve()
        if not resolved.exists():
            print(f"error: scan path does not exist: {raw_path}", file=sys.stderr)
            return 2
        resolved_paths.append(resolved)

    if not args.offline and not Path(args.crane).exists() and shutil.which(args.crane) is None:
        print(
            "error: crane is required; install it, pass --crane /path/to/crane, or use --offline",
            file=sys.stderr,
        )
        return 2

    try:
        config = load_config(args.config)
    except RuntimeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    repo_root = Path(__file__).resolve().parent.parent

    # Merge uses across multiple --path arguments.
    merged: dict[str, ImageUse] = {}
    for scan_path in resolved_paths:
        try:
            uses = collect_images(
                scan_path,
                overrides=config.overrides,
                base_dir=repo_root,
                ignore_paths=config.ignore_paths,
            )
        except ValueError as error:
            print(f"error: scan path must be inside the repository: {error}", file=sys.stderr)
            return 2
        for use in uses:
            key = use.reference.full_reference
            existing = merged.get(key)
            if existing is None:
                merged[key] = use
            else:
                for loc in use.locations:
                    if loc not in existing.locations:
                        existing.locations.append(loc)
                for target in use.targets:
                    if target not in existing.targets:
                        existing.targets.append(target)

    all_uses = sorted(merged.values(), key=lambda u: u.reference.full_reference)
    if not all_uses:
        print(f"No image references found under {', '.join(str(p) for p in scan_paths)}")
        return 0

    ignored_registries = {
        reg.lower() for reg in [*config.ignore_registries, *args.ignore_registry]
    }
    active_uses: list[ImageUse] = []
    skipped: list[dict[str, object]] = []
    for use in all_uses:
        if use.reference.registry.lower() in ignored_registries:
            skipped.append(
                {
                    "current": use.reference.full_reference,
                    "reason": f"registry {use.reference.registry} is ignored",
                    "locations": [f"{loc.path}:{loc.line}" for loc in use.locations],
                }
            )
            continue
        if args.filter and not _matches_any(args.filter, use):
            continue
        if args.exclude and _matches_any(args.exclude, use):
            skipped.append(
                {
                    "current": use.reference.full_reference,
                    "reason": "matched --exclude pattern",
                    "locations": [f"{loc.path}:{loc.line}" for loc in use.locations],
                }
            )
            continue
        active_uses.append(use)

    drift = detect_drift(active_uses)
    results_by_index: dict[int, dict[str, object]] = {}
    errors_by_index: dict[int, dict[str, object]] = {}

    if args.offline:
        for idx, use in enumerate(active_uses):
            results_by_index[idx] = build_offline_result(use)
    else:
        crane = Crane(args.crane, timeout=args.timeout)
        show_progress = (
            sys.stderr.isatty()
            and output_format != "json"
            and len(active_uses) > 1
        )
        completed = 0

        def _worker(idx: int, use: ImageUse) -> tuple[int, dict[str, object] | None, dict[str, object] | None]:
            try:
                return idx, check_image(use, crane, args.allow_major), None
            except RegistryError as error:
                return (
                    idx,
                    None,
                    {
                        "status": "error",
                        "error_kind": error.kind,
                        "registry": use.reference.registry,
                        "repository": use.reference.repository,
                        "current_tag": None if use.reference.is_digest_only else use.reference.tag,
                        "current": use.reference.full_reference,
                        "error": str(error),
                        "locations": [f"{loc.path}:{loc.line}" for loc in use.locations],
                    },
                )
            except RuntimeError as error:
                return (
                    idx,
                    None,
                    {
                        "status": "error",
                        "error_kind": classify_registry_error(str(error)),
                        "registry": use.reference.registry,
                        "repository": use.reference.repository,
                        "current_tag": None if use.reference.is_digest_only else use.reference.tag,
                        "current": use.reference.full_reference,
                        "error": str(error),
                        "locations": [f"{loc.path}:{loc.line}" for loc in use.locations],
                    },
                )

        with ThreadPoolExecutor(max_workers=args.workers) as executor:
            futures = [
                executor.submit(_worker, idx, use)
                for idx, use in enumerate(active_uses)
            ]
            for future in as_completed(futures):
                idx, res, err = future.result()
                if res is not None:
                    results_by_index[idx] = res
                if err is not None:
                    errors_by_index[idx] = err
                completed += 1
                if show_progress:
                    print(
                        f"\rChecking images... {completed}/{len(active_uses)}",
                        end="",
                        file=sys.stderr,
                        flush=True,
                    )
        if show_progress:
            print("\r" + " " * 40 + "\r", end="", file=sys.stderr, flush=True)

    ordered_pairs: list[tuple[ImageUse, dict[str, object]]] = []
    results: list[dict[str, object]] = []
    for idx in sorted(results_by_index):
        res = results_by_index[idx]
        if args.only_update_type and res["status"] == "outdated":
            if res.get("update_type") not in args.only_update_type:
                continue
        results.append(res)
        ordered_pairs.append((active_uses[idx], res))

    errors = [errors_by_index[idx] for idx in sorted(errors_by_index)]

    by_update_type: dict[str, int] = {}
    for res in results:
        if res["status"] == "outdated":
            ut = str(res.get("update_type", "other"))
            by_update_type[ut] = by_update_type.get(ut, 0) + 1

    summary: dict[str, object] = {
        "total": len(active_uses),
        "current": sum(1 for r in results if r["status"] == "current"),
        "outdated": sum(1 for r in results if r["status"] == "outdated"),
        "untracked": sum(1 for r in results if r["status"] == "untracked"),
        "errors": len(errors),
        "skipped": len(skipped),
        "drift_groups": len(drift),
        "by_update_type": by_update_type,
        "duration_seconds": round(time.monotonic() - started, 3),
    }

    changed_files: dict[Path, tuple[str, str]] = {}
    apply_notes: list[str] = []
    if args.diff or args.apply:
        changed_files, apply_notes = compute_file_updates(
            ordered_pairs,
            repo_root=repo_root,
            include_flux_managed=args.include_flux_managed,
        )
        if args.apply:
            for file_path, (_, updated_text) in changed_files.items():
                file_path.write_text(updated_text, encoding="utf-8")

    use_color = (
        not args.no_color
        and os.environ.get("NO_COLOR") is None
        and sys.stdout.isatty()
        and output_format == "text"
    )
    palette = _Palette(use_color)

    if output_format == "json":
        payload: dict[str, object] = {
            "summary": summary,
            "images": results,
            "errors": errors,
            "drift": drift,
            "skipped": skipped,
        }
        if args.diff or args.apply:
            payload["modified_files"] = [
                _format_display_path(p, repo_root) for p in changed_files
            ]
            payload["apply_notes"] = apply_notes
        print(json.dumps(payload, indent=2))
    elif output_format == "table":
        print(format_table_report(results, errors, drift, summary, args.all))
    elif output_format == "markdown":
        print(format_markdown_report(results, errors, drift, summary, args.all))
    else:
        out_text, err_text = format_text_report(
            results, errors, drift, summary, args.all, palette
        )
        if out_text:
            print(out_text)
        if err_text:
            print(err_text, file=sys.stderr)

    if (args.diff or args.apply) and output_format != "json":
        diff_text = render_unified_diff(changed_files, repo_root)
        if apply_notes:
            for note in apply_notes:
                print(f"[note] {note}", file=sys.stderr)
        if diff_text:
            print()
            print(diff_text, end="")
            if args.apply:
                print(f"\nApplied updates to {len(changed_files)} file(s).")
        elif args.apply or args.diff:
            print("\nNo file modifications required.")

    if errors:
        return 2
    return 1 if any(result["status"] == "outdated" for result in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
