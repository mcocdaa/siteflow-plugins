import argparse
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

SVG_NS = "http://www.w3.org/2000/svg"
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
CSS_FORBIDDEN_RE = re.compile(
    r"[\x00-\x1f\x7f;{}<>\\`@]|/\*|\*/|<!--|-->|"
    r"(?:url|expression|image-set|var)\s*\(|"
    r"(?:javascript|vbscript|data|behavior|-moz-binding)\s*:|@import",
    re.IGNORECASE,
)
CSS_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
CSS_FUNC_COLOR_RE = re.compile(
    r"^(?:rgb|rgba|hsl|hsla)\(\s*[0-9.]+%?(?:\s*[,/\s]\s*[0-9.]+%?){2,3}\s*\)$",
    re.IGNORECASE,
)
CSS_NAMED_COLORS = frozenset({"transparent", "currentcolor", "white", "black"})
CSS_LENGTH_RE = re.compile(r"^(?:0|[0-9]{1,3}(?:\.[0-9]{1,2})?(?:px|rem|em|%))$")
CSS_FONT_PART_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\s+[A-Za-z0-9_-]+)*$")
CSS_SHADOW_RE = re.compile(
    r"^(?:inset\s+)?(?:-?[0-9]{1,3}(?:\.[0-9]{1,2})?(?:px)?\s+){2,4}"
    r"(?:#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})|"
    r"(?:rgb|rgba|hsl|hsla)\(\s*[0-9.]+%?(?:\s*[,/\s]\s*[0-9.]+%?){2,3}\s*\))$",
    re.IGNORECASE,
)
XML_DECL_RE = re.compile(r"^\s*<\?xml(?:\s+[^?]*)?\?>", re.IGNORECASE)
SVG_FORBIDDEN_SYNTAX_RE = re.compile(
    r"<!(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST|\[CDATA\[)|<\?xml-stylesheet|<\?",
    re.IGNORECASE,
)
SVG_DANGEROUS_VALUE_RE = re.compile(
    r"(?:javascript|vbscript|data|http|https)\s*:|expression\s*\(",
    re.IGNORECASE,
)
SVG_RAW_FORBIDDEN_RE = re.compile(
    r"<\s*script\b|foreignobject|\bon[a-z]+\s*=|javascript\s*:|vbscript\s*:|https?://",
    re.IGNORECASE,
)
SVG_NS_ATTR_RE = re.compile(r'\bxmlns\s*=\s*["\']http://www\.w3\.org/2000/svg["\']', re.IGNORECASE)


@dataclass(frozen=True)
class PackContract:
    schema_version: int
    max_plugins_per_pack: int
    max_pack_archive_bytes: int
    max_pack_extract_bytes: int
    max_pack_zip_entries: int
    max_expansion_ratio: int
    max_asset_file_bytes: int
    max_manifest_bytes: int
    max_assets_per_kind: int
    max_config_fields: int
    max_select_options: int
    max_theme_tokens: int
    max_theme_token_len: int
    max_icon_overrides: int
    max_svg_elements: int
    max_svg_depth: int
    allowed_targets: frozenset[str]
    allowed_pages: frozenset[str]
    allowed_capabilities: frozenset[str]
    allowed_slots: frozenset[str]
    allowed_mount_tags: frozenset[str]
    allowed_field_kinds: frozenset[str]
    allowed_asset_exts: frozenset[str]
    allowed_override_icons: frozenset[str]
    all_theme_tokens: frozenset[str]
    color_theme_tokens: frozenset[str]
    length_theme_tokens: frozenset[str]
    font_theme_tokens: frozenset[str]
    shadow_theme_tokens: frozenset[str]
    pack_id_re: re.Pattern[str]
    ext_id_re: re.Pattern[str]
    semver_re: re.Pattern[str]
    icon_re: re.Pattern[str]
    plugin_path_re: re.Pattern[str]
    field_key_re: re.Pattern[str]
    safe_css_class_re: re.Pattern[str]
    svg_forbidden_tags: frozenset[str]


def load_contract(contract_path: Path) -> tuple[dict[str, Any], PackContract]:
    if not contract_path.is_file() or contract_path.is_symlink():
        raise RuntimeError(f"missing contract file: {contract_path}")
    raw = json.loads(contract_path.read_text(encoding="utf-8"))
    limits = raw["limits"]
    allowlists = raw["allowlists"]
    theme_tokens = raw["theme_tokens"]
    patterns = raw["patterns"]
    contract = PackContract(
        schema_version=int(raw["schema_version"]),
        max_plugins_per_pack=int(limits["max_plugins_per_pack"]),
        max_pack_archive_bytes=int(limits["max_pack_archive_bytes"]),
        max_pack_extract_bytes=int(limits["max_pack_extract_bytes"]),
        max_pack_zip_entries=int(limits["max_pack_zip_entries"]),
        max_expansion_ratio=int(limits["max_expansion_ratio"]),
        max_asset_file_bytes=int(limits["max_asset_file_bytes"]),
        max_manifest_bytes=int(limits["max_manifest_bytes"]),
        max_assets_per_kind=int(limits["max_assets_per_kind"]),
        max_config_fields=int(limits["max_config_fields"]),
        max_select_options=int(limits["max_select_options"]),
        max_theme_tokens=int(limits["max_theme_tokens"]),
        max_theme_token_len=int(limits["max_theme_token_len"]),
        max_icon_overrides=int(limits["max_icon_overrides"]),
        max_svg_elements=int(limits["max_svg_elements"]),
        max_svg_depth=int(limits["max_svg_depth"]),
        allowed_targets=frozenset(allowlists["targets"]),
        allowed_pages=frozenset(allowlists["pages"]),
        allowed_capabilities=frozenset(allowlists["capabilities"]),
        allowed_slots=frozenset(allowlists["slots"]),
        allowed_mount_tags=frozenset(allowlists["mount_tags"]),
        allowed_field_kinds=frozenset(allowlists["field_kinds"]),
        allowed_asset_exts=frozenset(allowlists["asset_exts"]),
        allowed_override_icons=frozenset(allowlists["override_icons"]),
        all_theme_tokens=frozenset(theme_tokens["all"]),
        color_theme_tokens=frozenset(theme_tokens["color"]),
        length_theme_tokens=frozenset(theme_tokens["length"]),
        font_theme_tokens=frozenset(theme_tokens["font"]),
        shadow_theme_tokens=frozenset(theme_tokens["shadow"]),
        pack_id_re=re.compile(patterns["pack_id"]),
        ext_id_re=re.compile(patterns["ext_id"]),
        semver_re=re.compile(patterns["semver"]),
        icon_re=re.compile(patterns["icon"]),
        plugin_path_re=re.compile(patterns["plugin_path"]),
        field_key_re=re.compile(patterns["field_key"]),
        safe_css_class_re=re.compile(patterns["safe_css_class"]),
        svg_forbidden_tags=frozenset(raw["svg"]["forbidden_tags"]),
    )
    return raw, contract


def _discover_siteflow_dir(root: Path, explicit: str | None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    elif env_dir := os.environ.get("SITEFLOW_DIR", "").strip():
        candidates.append(Path(env_dir).expanduser())
    else:
        candidates.append(root.parent / "SiteFlow")
    for candidate in candidates:
        if (candidate / "app" / "extensions" / "pack_validator.py").is_file():
            return candidate.resolve()
    return None


def _siteflow_python(siteflow_dir: Path) -> str:
    for rel in (".venv/bin/python", ".venv/Scripts/python.exe"):
        venv_py = siteflow_dir / rel
        if venv_py.is_file() and os.access(venv_py, os.X_OK):
            return str(venv_py)
    return sys.executable


def _run_via_siteflow(
    root: Path,
    siteflow_dir: Path,
    contract_path: Path,
    *,
    as_json: bool = False,
) -> int | None:
    py = _siteflow_python(siteflow_dir)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(siteflow_dir)

    export_proc = subprocess.run(
        [py, "-m", "app.extensions.pack_validator", "--export-contract"],
        cwd=siteflow_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if export_proc.returncode != 0:
        if explicit_siteflow := (os.environ.get("SITEFLOW_DIR") or "").strip():
            print(
                f"ERROR: SiteFlow validator failed in {explicit_siteflow}: {export_proc.stderr.strip()}",
                file=sys.stderr,
            )
            return 1
        return None

    live_contract = json.loads(export_proc.stdout)
    local_contract = json.loads(contract_path.read_text(encoding="utf-8")) if contract_path.is_file() else None
    if local_contract != live_contract:
        print(
            "ERROR: schema/pack-contract.json drifted from SiteFlow. Re-export with:\n"
            f"  cd {siteflow_dir.name} && uv run --frozen python -m app.extensions.pack_validator "
            f"--export-contract ../{root.name}/schema/pack-contract.json",
            file=sys.stderr,
        )
        return 1

    val_proc = subprocess.run(
        [py, "-m", "app.extensions.pack_validator", str(root), "--json"],
        cwd=siteflow_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if val_proc.returncode != 0:
        detail = val_proc.stdout.strip() or val_proc.stderr.strip()
        try:
            parsed = json.loads(val_proc.stdout)
            detail = parsed.get("error") or detail
        except json.JSONDecodeError:
            pass
        print(f"ERROR: {detail}", file=sys.stderr)
        return 1

    report = json.loads(val_proc.stdout)
    report["source"] = "siteflow"
    if as_json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(
            f"validate_pack: OK (source=siteflow, plugins={report['plugins']}, assets={report['assets']}, "
            f"js={report['js']}, svgs={report['svgs']}, zip={report['zip_bytes']} bytes)"
        )
    return 0


def _split_xml_name(tag: str) -> tuple[str, str]:
    if tag.startswith("{") and "}" in tag:
        ns, local = tag[1:].split("}", 1)
        return ns, local
    return "", tag


def _read_json(path: Path, label: str, contract: PackContract, errors: list[str]) -> dict[str, Any] | None:
    if not path.is_file() or path.is_symlink():
        errors.append(f"{label}: missing regular file")
        return None
    if path.stat().st_size > contract.max_manifest_bytes:
        errors.append(f"{label}: exceeds {contract.max_manifest_bytes} bytes")
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        errors.append(f"{label}: invalid UTF-8 JSON ({exc})")
        return None
    if not isinstance(parsed, dict):
        errors.append(f"{label}: root must be a JSON object")
        return None
    return parsed


def _check_str(
    obj: dict[str, Any],
    key: str,
    label: str,
    errors: list[str],
    *,
    required: bool = False,
    min_len: int = 0,
    max_len: int = 200,
) -> str:
    val = obj.get(key)
    if val is None:
        if required:
            errors.append(f"{label}: missing required field {key}")
        return ""
    if not isinstance(val, str):
        errors.append(f"{label}.{key}: must be a string")
        return ""
    cleaned = val.strip()
    if len(cleaned) < min_len or len(cleaned) > max_len:
        errors.append(f"{label}.{key}: length must be {min_len}..{max_len}")
    if CONTROL_RE.search(cleaned.replace("\n", "").replace("\r", "")):
        errors.append(f"{label}.{key}: contains control characters")
    return cleaned


def _normalize_asset_rel(raw: object, expected_suffix: str, label: str, errors: list[str]) -> str | None:
    if not isinstance(raw, str):
        errors.append(f"{label}: asset path must be a string")
        return None
    stripped = raw.strip()
    if stripped.startswith(("/", "\\")) or "://" in stripped or "\x00" in stripped or ":" in stripped:
        errors.append(f"{label}: unsafe asset path {raw!r}")
        return None
    normalized = stripped.replace("\\", "/")
    if ".." in normalized.split("/"):
        errors.append(f"{label}: path traversal in asset path {raw!r}")
        return None
    if not normalized.startswith("assets/"):
        errors.append(f"{label}: asset path {raw!r} must live under assets/")
        return None
    rel_raw = normalized.removeprefix("assets/")
    parts = PurePosixPath(rel_raw).parts
    if not parts or any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        errors.append(f"{label}: invalid asset path segments in {raw!r}")
        return None
    rel = PurePosixPath(*parts).as_posix()
    if not rel.lower().endswith(expected_suffix):
        errors.append(f"{label}: asset path {raw!r} must end with {expected_suffix}")
        return None
    return rel


def _validate_tokens(raw_tokens: object, label: str, contract: PackContract, errors: list[str]) -> None:
    if raw_tokens is None:
        return
    if not isinstance(raw_tokens, dict) or len(raw_tokens) > contract.max_theme_tokens:
        errors.append(f"{label}.tokens: must be an object with <= {contract.max_theme_tokens} entries")
        return
    for key, val in raw_tokens.items():
        if not isinstance(key, str) or key.strip() not in contract.all_theme_tokens:
            errors.append(f"{label}.tokens: unsupported token key {key!r}")
            continue
        if not isinstance(val, str):
            errors.append(f"{label}.tokens.{key}: value must be a string")
            continue
        k = key.strip()
        v = val.strip()
        if not v or len(v) > contract.max_theme_token_len or CSS_FORBIDDEN_RE.search(v):
            errors.append(f"{label}.tokens.{k}: unsafe or empty CSS value {v!r}")
            continue
        if k in contract.color_theme_tokens:
            if not (CSS_HEX_COLOR_RE.match(v) or CSS_FUNC_COLOR_RE.match(v) or v.lower() in CSS_NAMED_COLORS):
                errors.append(f"{label}.tokens.{k}: invalid CSS color {v!r}")
        elif k in contract.length_theme_tokens:
            if not CSS_LENGTH_RE.match(v):
                errors.append(f"{label}.tokens.{k}: invalid CSS length {v!r}")
        elif k in contract.font_theme_tokens:
            parts = [p.strip().strip("'\"") for p in v.split(",") if p.strip()]
            if not parts or any(not CSS_FONT_PART_RE.match(p) for p in parts):
                errors.append(f"{label}.tokens.{k}: invalid CSS font-family {v!r}")
        elif k in contract.shadow_theme_tokens and not CSS_SHADOW_RE.match(v):
            errors.append(f"{label}.tokens.{k}: invalid CSS box-shadow {v!r}")


def _validate_config_schema(raw_schema: object, label: str, contract: PackContract, errors: list[str]) -> None:
    if raw_schema is None:
        return
    if not isinstance(raw_schema, list) or len(raw_schema) > contract.max_config_fields:
        errors.append(f"{label}.config_schema: must be a list with <= {contract.max_config_fields} fields")
        return
    seen_keys: set[str] = set()
    for idx, item in enumerate(raw_schema):
        item_label = f"{label}.config_schema[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{item_label}: must be an object")
            continue
        key = _check_str(item, "key", item_label, errors, required=True, min_len=1, max_len=40)
        if key and (not contract.field_key_re.match(key) or key in seen_keys):
            errors.append(f"{item_label}.key: invalid or duplicate key {key!r}")
        seen_keys.add(key)
        kind = _check_str(item, "kind", item_label, errors, required=True, min_len=1, max_len=20)
        if kind and kind not in contract.allowed_field_kinds:
            errors.append(f"{item_label}.kind: unsupported field kind {kind!r}")
        label_key = "label_default" if "label_default" in item else "label"
        _check_str(item, label_key, item_label, errors, required=True, min_len=1, max_len=80)
        if kind == "select":
            raw_opts = item.get("options")
            if not isinstance(raw_opts, list) or not (1 <= len(raw_opts) <= contract.max_select_options):
                errors.append(f"{item_label}.options: must have 1..{contract.max_select_options} options")
                continue
            seen_vals: set[str] = set()
            for opt_idx, opt in enumerate(raw_opts):
                opt_label = f"{item_label}.options[{opt_idx}]"
                if not isinstance(opt, dict):
                    errors.append(f"{opt_label}: must be an object")
                    continue
                val = _check_str(opt, "value", opt_label, errors, required=True, min_len=1, max_len=60)
                if val in seen_vals:
                    errors.append(f"{opt_label}.value: duplicate option value {val!r}")
                seen_vals.add(val)
                ol_key = "label_default" if "label_default" in opt else "label"
                _check_str(opt, ol_key, opt_label, errors, required=True, min_len=1, max_len=80)
            default_val = item.get("default")
            if default_val is not None and default_val not in seen_vals:
                errors.append(f"{item_label}.default: {default_val!r} not in select options")
        elif kind in ("text", "textarea"):
            max_len = item.get("max_length")
            if max_len is not None and (
                isinstance(max_len, bool) or not isinstance(max_len, int) or max_len < 1
            ):
                errors.append(f"{item_label}.max_length: must be a positive integer")
        elif kind in ("number", "range"):
            raw_min = item.get("min_value", item.get("min"))
            raw_max = item.get("max_value", item.get("max"))
            raw_step = item.get("step")
            for bound_name, bound_val in (("min", raw_min), ("max", raw_max)):
                if bound_val is not None and (
                    isinstance(bound_val, bool) or not isinstance(bound_val, (int, float))
                ):
                    errors.append(f"{item_label}.{bound_name}: must be a number")
            if (
                isinstance(raw_min, (int, float))
                and not isinstance(raw_min, bool)
                and isinstance(raw_max, (int, float))
                and not isinstance(raw_max, bool)
                and raw_min > raw_max
            ):
                errors.append(f"{item_label}: min cannot exceed max")
            if raw_step is not None and (
                isinstance(raw_step, bool) or not isinstance(raw_step, (int, float)) or raw_step <= 0
            ):
                errors.append(f"{item_label}.step: must be a positive number")


def _validate_targeting(manifest: dict[str, Any], label: str, contract: PackContract, errors: list[str]) -> None:
    requires_set: set[str] = set()
    excludes_set: set[str] = set()
    has_cap_decl = False
    for field_name, dest in (("requires", requires_set), ("excludes", excludes_set)):
        raw_caps = manifest.get(field_name)
        if raw_caps is None:
            continue
        has_cap_decl = True
        if not isinstance(raw_caps, list):
            errors.append(f"{label}.{field_name}: must be a list of capability names")
            continue
        for item in raw_caps:
            if not isinstance(item, str) or item not in contract.allowed_capabilities:
                errors.append(f"{label}.{field_name}: unknown capability {item!r}")
            else:
                dest.add(item)
    overlap = sorted(requires_set & excludes_set)
    if overlap:
        errors.append(f"{label}: requires and excludes cannot overlap ({', '.join(overlap)})")

    raw_targets = manifest.get("targets")
    if raw_targets is None:
        if not has_cap_decl:
            errors.append(f"{label}.targets: must be a non-empty list when requires/excludes are omitted")
    elif not isinstance(raw_targets, list) or not raw_targets:
        errors.append(f"{label}.targets: must be a non-empty list")
    else:
        for t in raw_targets:
            if not isinstance(t, str) or t not in contract.allowed_targets:
                errors.append(f"{label}.targets: invalid target {t!r}")

    raw_pages = manifest.get("pages")
    if raw_pages is not None:
        if not isinstance(raw_pages, list) or not raw_pages:
            errors.append(f"{label}.pages: must be a non-empty list when present")
        else:
            for p in raw_pages:
                if not isinstance(p, str) or p not in contract.allowed_pages:
                    errors.append(f"{label}.pages: invalid page {p!r}")


def validate_svg_file(svg_path: Path, rel_label: str, contract: PackContract, errors: list[str]) -> None:
    raw = svg_path.read_bytes()
    if not raw or len(raw) > contract.max_asset_file_bytes:
        errors.append(f"{rel_label}: SVG empty or exceeds {contract.max_asset_file_bytes} bytes")
        return
    if b"\x00" in raw:
        errors.append(f"{rel_label}: SVG contains null byte")
        return
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        errors.append(f"{rel_label}: SVG invalid UTF-8 ({exc})")
        return

    cleaned = XML_DECL_RE.sub("", text.removeprefix("\ufeff"), count=1).strip()
    if not cleaned:
        errors.append(f"{rel_label}: SVG content is empty")
        return
    if SVG_FORBIDDEN_SYNTAX_RE.search(cleaned):
        errors.append(f"{rel_label}: SVG contains forbidden XML declaration or processing instruction")

    scrubbed = SVG_NS_ATTR_RE.sub("", cleaned)
    raw_match = SVG_RAW_FORBIDDEN_RE.search(scrubbed)
    if raw_match:
        errors.append(f"{rel_label}: SVG contains forbidden pattern {raw_match.group(0)!r}")

    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as exc:
        errors.append(f"{rel_label}: invalid SVG XML ({exc})")
        return

    root_ns, root_local = _split_xml_name(root.tag)
    if root_ns not in ("", SVG_NS) or root_local.lower() != "svg":
        errors.append(f"{rel_label}: root element must be <svg>")
        return

    element_count = 0

    def walk(node: ET.Element, depth: int) -> None:
        nonlocal element_count
        if depth > contract.max_svg_depth:
            errors.append(f"{rel_label}: SVG nesting exceeds {contract.max_svg_depth}")
            return
        ns, local = _split_xml_name(node.tag)
        lowered = local.lower()
        if lowered in contract.svg_forbidden_tags or lowered.startswith("animate"):
            errors.append(f"{rel_label}: forbidden SVG element <{local}>")
        if ns not in ("", SVG_NS):
            errors.append(f"{rel_label}: unsupported XML namespace {ns!r}")
        element_count += 1
        if element_count > contract.max_svg_elements:
            errors.append(f"{rel_label}: SVG element count exceeds {contract.max_svg_elements}")
            return
        for attr_key, attr_val in node.attrib.items():
            _, attr_local = _split_xml_name(attr_key)
            attr_lower = attr_local.lower()
            if attr_lower.startswith("on") or attr_lower in ("style", "href"):
                errors.append(f"{rel_label}: forbidden SVG attribute {attr_local!r}")
            compact = re.sub(r"[\x00-\x20\x7f]+", "", attr_val)
            if SVG_DANGEROUS_VALUE_RE.search(compact):
                errors.append(f"{rel_label}: dangerous SVG attribute value in {attr_local!r}")
        for child in node:
            walk(child, depth + 1)

    walk(root, 0)


def check_repo_tree(root: Path, errors: list[str]) -> list[Path]:
    root_resolved = root.resolve()
    files: list[Path] = []
    for candidate in sorted(root.rglob("*")):
        rel = candidate.relative_to(root)
        if ".git" in rel.parts:
            continue
        if candidate.is_symlink():
            errors.append(f"symlink not allowed: {rel.as_posix()}")
            continue
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root_resolved):
            errors.append(f"path escapes repository root: {rel.as_posix()}")
            continue
        if candidate.is_file():
            files.append(candidate)
    return files


def validate_pack_standalone(root: Path, contract: PackContract, errors: list[str]) -> tuple[list[str], int, int]:
    pack_manifest = _read_json(root / "siteflow-pack.json", "siteflow-pack.json", contract, errors)
    if pack_manifest is None:
        return [], 0, 0

    schema_version = pack_manifest.get("schema_version")
    if type(schema_version) is not int or schema_version != contract.schema_version:
        errors.append(f"siteflow-pack.json.schema_version: must be integer {contract.schema_version}")

    pack_id = _check_str(
        pack_manifest, "id", "siteflow-pack.json", errors, required=True, min_len=2, max_len=32
    )
    if pack_id and (pack_id == "official" or "--" in pack_id or not contract.pack_id_re.match(pack_id)):
        errors.append(f"siteflow-pack.json.id: invalid pack id {pack_id!r}")

    _check_str(pack_manifest, "name", "siteflow-pack.json", errors, required=True, min_len=1, max_len=80)
    _check_str(pack_manifest, "name_en", "siteflow-pack.json", errors, max_len=80)
    _check_str(pack_manifest, "description", "siteflow-pack.json", errors, max_len=300)
    _check_str(pack_manifest, "description_en", "siteflow-pack.json", errors, max_len=300)
    _check_str(pack_manifest, "author", "siteflow-pack.json", errors, max_len=80)

    pack_version = _check_str(
        pack_manifest, "version", "siteflow-pack.json", errors, required=True, min_len=1, max_len=40
    )
    if pack_version and not contract.semver_re.match(pack_version):
        errors.append(f"siteflow-pack.json.version: invalid semver {pack_version!r}")

    homepage = _check_str(pack_manifest, "homepage", "siteflow-pack.json", errors, max_len=300)
    if homepage:
        parsed_hp = urlparse(homepage)
        if parsed_hp.scheme.lower() not in ("http", "https") or not parsed_hp.hostname:
            errors.append(f"siteflow-pack.json.homepage: must be http(s):// URL ({homepage!r})")

    raw_plugins = pack_manifest.get("plugins")
    if not isinstance(raw_plugins, list) or not (1 <= len(raw_plugins) <= contract.max_plugins_per_pack):
        errors.append(f"siteflow-pack.json.plugins: must list 1..{contract.max_plugins_per_pack} plugins")
        return [], 0, 0

    declared_ids: list[str] = []
    seen_ids: set[str] = set()
    for rel in raw_plugins:
        if not isinstance(rel, str):
            errors.append("siteflow-pack.json.plugins: entry must be a string")
            continue
        match = contract.plugin_path_re.match(rel.strip().replace("\\", "/"))
        if not match:
            errors.append(f"siteflow-pack.json.plugins: invalid path {rel!r}")
            continue
        local_id = match.group(1)
        if local_id in seen_ids:
            errors.append(f"siteflow-pack.json.plugins: duplicate plugin {local_id!r}")
            continue
        seen_ids.add(local_id)
        declared_ids.append(local_id)

    plugins_root = root / "plugins"
    if plugins_root.is_dir():
        disk_ids = sorted(
            entry.name
            for entry in plugins_root.iterdir()
            if entry.is_dir() and not entry.name.startswith(".")
        )
        undeclared = sorted(set(disk_ids) - seen_ids)
        if undeclared:
            errors.append(f"siteflow-pack.json.plugins missing plugin directories: {', '.join(undeclared)}")

    total_assets = 0
    total_svgs = 0
    for local_id in declared_ids:
        plugin_dir = root / "plugins" / local_id
        if not plugin_dir.is_dir():
            errors.append(f"plugins/{local_id}: directory does not exist")
            continue
        label = f"plugins/{local_id}/plugin.json"
        manifest = _read_json(plugin_dir / "plugin.json", label, contract, errors)
        if manifest is None:
            continue

        p_schema = manifest.get("schema_version")
        if type(p_schema) is not int or p_schema != contract.schema_version:
            errors.append(f"{label}.schema_version: must be integer {contract.schema_version}")

        p_id = _check_str(manifest, "id", label, errors, required=True, min_len=2, max_len=32)
        if p_id and (not contract.ext_id_re.match(p_id) or p_id != local_id):
            errors.append(f"{label}.id: must match directory name {local_id!r}")

        _check_str(manifest, "name", label, errors, required=True, min_len=1, max_len=80)
        _check_str(manifest, "name_en", label, errors, max_len=80)
        _check_str(manifest, "description", label, errors, max_len=300)
        _check_str(manifest, "description_en", label, errors, max_len=300)

        p_ver = _check_str(manifest, "version", label, errors, required=True, min_len=1, max_len=40)
        if p_ver and not contract.semver_re.match(p_ver):
            errors.append(f"{label}.version: invalid semver {p_ver!r}")

        icon = _check_str(manifest, "icon", label, errors, max_len=32)
        if icon and not contract.icon_re.match(icon):
            errors.append(f"{label}.icon: invalid icon key {icon!r}")

        _validate_targeting(manifest, label, contract, errors)

        slot = manifest.get("slot")
        if not isinstance(slot, str) or slot not in contract.allowed_slots:
            errors.append(f"{label}.slot: invalid or missing slot {slot!r}")

        raw_mount = manifest.get("mount")
        if raw_mount is not None:
            if not isinstance(raw_mount, dict):
                errors.append(f"{label}.mount: must be an object")
            else:
                tag = _check_str(raw_mount, "tag", f"{label}.mount", errors, max_len=20) or "div"
                if tag not in contract.allowed_mount_tags:
                    errors.append(f"{label}.mount.tag: unsupported tag {tag!r}")
                raw_cls = _check_str(raw_mount, "class", f"{label}.mount", errors, max_len=200)
                if raw_cls:
                    tokens = raw_cls.split()
                    if len(tokens) > 8:
                        errors.append(f"{label}.mount.class: exceeds 8 CSS classes")
                    for token in tokens:
                        if not contract.safe_css_class_re.match(token):
                            errors.append(f"{label}.mount.class: invalid class token {token!r}")
                _check_str(raw_mount, "aria_label", f"{label}.mount", errors, max_len=80)

        _validate_tokens(manifest.get("tokens"), label, contract, errors)
        _validate_config_schema(manifest.get("config_schema"), label, contract, errors)

        declared_asset_rels: list[str] = []
        raw_overrides = manifest.get("icon_overrides")
        if raw_overrides is not None:
            if not isinstance(raw_overrides, dict) or len(raw_overrides) > contract.max_icon_overrides:
                errors.append(
                    f"{label}.icon_overrides: must be an object with <= {contract.max_icon_overrides} items"
                )
            else:
                for icon_key, icon_path in raw_overrides.items():
                    if not isinstance(icon_key, str) or icon_key.strip() not in contract.allowed_override_icons:
                        errors.append(f"{label}.icon_overrides: unsupported icon key {icon_key!r}")
                    rel_svg = _normalize_asset_rel(
                        icon_path, ".svg", f"{label}.icon_overrides.{icon_key}", errors
                    )
                    if rel_svg is not None:
                        declared_asset_rels.append(rel_svg)

        raw_assets = manifest.get("assets")
        if not isinstance(raw_assets, dict):
            errors.append(f"{label}.assets: must be an object")
        else:
            for kind, ext in (("css", ".css"), ("js", ".js")):
                items = raw_assets.get(kind, [])
                if not isinstance(items, list) or len(items) > contract.max_assets_per_kind:
                    errors.append(
                        f"{label}.assets.{kind}: must be a list with <= {contract.max_assets_per_kind} entries"
                    )
                    continue
                for entry in items:
                    rel_asset = _normalize_asset_rel(entry, ext, f"{label}.assets.{kind}", errors)
                    if rel_asset is not None:
                        declared_asset_rels.append(rel_asset)

        assets_dir = plugin_dir / "assets"
        existing_assets: set[str] = set()
        if assets_dir.exists():
            if assets_dir.is_symlink() or not assets_dir.is_dir():
                errors.append(f"plugins/{local_id}/assets: must be a regular directory")
            else:
                for item in sorted(assets_dir.rglob("*")):
                    rel_item = item.relative_to(assets_dir)
                    rel_posix = rel_item.as_posix()
                    full_label = f"plugins/{local_id}/assets/{rel_posix}"
                    if any(part.startswith(".") for part in rel_item.parts):
                        errors.append(f"{full_label}: hidden asset path not allowed")
                        continue
                    if item.is_dir():
                        continue
                    total_assets += 1
                    existing_assets.add(rel_posix)
                    suffix = item.suffix.lower()
                    if suffix not in contract.allowed_asset_exts:
                        errors.append(f"{full_label}: disallowed asset extension {suffix or item.name!r}")
                    size = item.stat().st_size
                    if size == 0 or size > contract.max_asset_file_bytes:
                        errors.append(
                            f"{full_label}: size {size} bytes must be 1..{contract.max_asset_file_bytes}"
                        )
                    if suffix == ".svg":
                        total_svgs += 1
                        validate_svg_file(item, full_label, contract, errors)

        for rel_asset in declared_asset_rels:
            if rel_asset not in existing_assets:
                errors.append(f"{label}: declared asset not found: assets/{rel_asset}")

    return declared_ids, total_assets, total_svgs


def check_all_js_syntax(root: Path, errors: list[str]) -> int:
    js_files = sorted((root / "plugins").glob("*/assets/*.js"))
    if not js_files:
        errors.append("no plugin JS files found under plugins/*/assets/*.js")
        return 0
    node_bin = shutil.which("node")
    if node_bin is None:
        errors.append("node executable not found on PATH for JS syntax check")
        return 0
    for js_file in js_files:
        proc = subprocess.run(
            [node_bin, "--check", str(js_file)], capture_output=True, text=True, check=False
        )
        if proc.returncode != 0:
            rel = js_file.relative_to(root).as_posix()
            detail = (proc.stderr or proc.stdout).strip()
            errors.append(f"{rel}: node --check failed ({detail})")
    return len(js_files)


def check_zip_smoke(
    root: Path,
    files: list[Path],
    declared_ids: list[str],
    contract: PackContract,
    errors: list[str],
) -> int:
    prefix = "siteflow-plugins-main/"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in files:
            rel = file_path.relative_to(root).as_posix()
            zf.writestr(f"{prefix}{rel}", file_path.read_bytes())

    archive_bytes = buf.getvalue()
    if len(archive_bytes) > contract.max_pack_archive_bytes:
        errors.append(
            f"ZIP smoke: archive size {len(archive_bytes)} exceeds {contract.max_pack_archive_bytes}"
        )
        return len(archive_bytes)

    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
        infos = zf.infolist()
        if len(infos) > contract.max_pack_zip_entries:
            errors.append(f"ZIP smoke: entry count {len(infos)} exceeds {contract.max_pack_zip_entries}")
        total_uncompressed = 0
        for info in infos:
            if info.flag_bits & 0x1:
                errors.append(f"ZIP smoke: encrypted entry {info.filename!r}")
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                errors.append(f"ZIP smoke: symlink entry {info.filename!r}")
            name = info.filename
            if name.startswith("/") or "\\" in name or ".." in PurePosixPath(name).parts:
                errors.append(f"ZIP smoke: unsafe entry path {name!r}")
            total_uncompressed += info.file_size
        if total_uncompressed > contract.max_pack_extract_bytes:
            errors.append(
                f"ZIP smoke: uncompressed size {total_uncompressed} exceeds {contract.max_pack_extract_bytes}"
            )
        compressed_base = max(len(archive_bytes), 1)
        if total_uncompressed / compressed_base > contract.max_expansion_ratio:
            errors.append("ZIP smoke: expansion ratio exceeds limit")

        with tempfile.TemporaryDirectory(prefix="sf-pack-smoke-") as tmp_dir:
            tmp_root = Path(tmp_dir)
            zf.extractall(tmp_root)
            unpacked_root = tmp_root / "siteflow-plugins-main"
            if not (unpacked_root / "siteflow-pack.json").is_file():
                errors.append("ZIP smoke: unpacked siteflow-pack.json missing")
            for local_id in declared_ids:
                if not (unpacked_root / "plugins" / local_id / "plugin.json").is_file():
                    errors.append(f"ZIP smoke: unpacked plugins/{local_id}/plugin.json missing")
    return len(archive_bytes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="validate_pack.py",
        description="Validate siteflow-plugins against SiteFlow's single-source pack contract.",
    )
    parser.add_argument(
        "--standalone",
        action="store_true",
        help="Validate directly against schema/pack-contract.json without delegating to SiteFlow",
    )
    parser.add_argument(
        "--siteflow-dir",
        default=None,
        help="Path to a local SiteFlow checkout (defaults to $SITEFLOW_DIR or sibling ../SiteFlow)",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON summary on stdout")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parent.parent
    contract_path = root / "schema" / "pack-contract.json"

    if not args.standalone:
        siteflow_dir = _discover_siteflow_dir(root, args.siteflow_dir)
        if siteflow_dir is not None:
            delegated = _run_via_siteflow(root, siteflow_dir, contract_path, as_json=args.as_json)
            if delegated is not None:
                return delegated
        elif args.siteflow_dir:
            print(f"ERROR: SiteFlow pack_validator not found under {args.siteflow_dir}", file=sys.stderr)
            return 1

    try:
        _, contract = load_contract(contract_path)
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        print(f"ERROR: failed to load {contract_path}: {exc}", file=sys.stderr)
        return 1

    errors: list[str] = []
    repo_files = check_repo_tree(root, errors)
    for file_path in repo_files:
        if file_path.suffix.lower() == ".svg" and "plugins" not in file_path.relative_to(root).parts[:1]:
            validate_svg_file(file_path, file_path.relative_to(root).as_posix(), contract, errors)

    declared_ids, asset_count, svg_count = validate_pack_standalone(root, contract, errors)
    js_count = check_all_js_syntax(root, errors)
    zip_size = check_zip_smoke(root, repo_files, declared_ids, contract, errors)

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    report = {
        "ok": True,
        "source": "contract",
        "plugins": len(declared_ids),
        "assets": asset_count,
        "js": js_count,
        "svgs": svg_count,
        "zip_bytes": zip_size,
    }
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(
            f"validate_pack: OK (source=contract, plugins={report['plugins']}, assets={report['assets']}, "
            f"js={report['js']}, svgs={report['svgs']}, zip={report['zip_bytes']} bytes)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
