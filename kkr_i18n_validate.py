#!/usr/bin/env python3
"""
KKR single-file i18n micro-framework validator.

Validates:
- embedded JSON payload in <script id="i18n-data" type="application/json">
- bundle structure: fallback/langs, per-language {strings, parts, links}
- keys referenced by HTML: data-i18n, data-i18n-parts, data-i18n-attr
- (optional) shared section schema used in the reference implementation
- (optional) parts token structure (safe "rich text" tokens)
- (optional) template override ids: <template id="ov-{lang}-{name}">

Designed to work without external dependencies (standard library only).

Exit codes:
  0 - ok (no errors)
  1 - validation errors
  2 - runtime/usage error
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, asdict
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple


ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


URLISH_ATTRS = {
    "href", "src", "action", "formaction", "poster", "cite", "data",
}


@dataclass
class Issue:
    severity: str  # "error" | "warn"
    code: str
    message: str
    where: Optional[str] = None

    def to_json(self) -> Dict[str, Any]:
        return asdict(self)


class I18nHTMLExtractor(HTMLParser):
    """
    Minimal HTML extractor:
    - finds <script id="i18n-data" type="application/json"> ... </script>
    - collects i18n key references from:
        * data-i18n
        * data-i18n-parts
        * data-i18n-attr="attr:key, attr2:key2"
    - collects data-override names and <template id="..."> ids
    """
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.i18n_json_text_chunks: List[str] = []
        self._in_i18n_data_script = False

        self.data_i18n_keys: List[Tuple[str, int]] = []
        self.data_i18n_parts_keys: List[Tuple[str, int]] = []
        self.data_i18n_attr_pairs: List[Tuple[str, str, int]] = []  # (attr, key, lineno)

        self.override_names: List[Tuple[str, int]] = []
        self.template_ids: List[Tuple[str, int]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}

        if tag.lower() == "script":
            sid = attr_map.get("id", "")
            stype = attr_map.get("type", "")
            if sid == "i18n-data" and stype.strip().lower() == "application/json":
                self._in_i18n_data_script = True
                self.i18n_json_text_chunks = []  # reset; last one wins

        # Key references
        if "data-i18n" in attr_map:
            key = attr_map.get("data-i18n", "").strip()
            if key:
                self.data_i18n_keys.append((key, self.getpos()[0]))

        if "data-i18n-parts" in attr_map:
            key = attr_map.get("data-i18n-parts", "").strip()
            if key:
                self.data_i18n_parts_keys.append((key, self.getpos()[0]))

        if "data-i18n-attr" in attr_map:
            raw = attr_map.get("data-i18n-attr", "")
            lineno = self.getpos()[0]
            # "href:docsGuide, aria-label:ui.langLabel"
            pairs = [p.strip() for p in raw.split(",") if p.strip()]
            for p in pairs:
                if ":" not in p:
                    continue
                a, k = [x.strip() for x in p.split(":", 1)]
                if a and k:
                    self.data_i18n_attr_pairs.append((a, k, lineno))

        if "data-override" in attr_map:
            name = attr_map.get("data-override", "").strip()
            if name:
                self.override_names.append((name, self.getpos()[0]))

        if tag.lower() == "template":
            tid = attr_map.get("id", "").strip()
            if tid:
                self.template_ids.append((tid, self.getpos()[0]))

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_i18n_data_script:
            self._in_i18n_data_script = False

    def handle_data(self, data: str) -> None:
        if self._in_i18n_data_script:
            self.i18n_json_text_chunks.append(data)

    @property
    def i18n_json_text(self) -> str:
        return "".join(self.i18n_json_text_chunks).strip()


def _is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def load_data_from_file(path: Path) -> Tuple[Optional[Dict[str, Any]], List[Issue], Optional[I18nHTMLExtractor]]:
    issues: List[Issue] = []
    extractor: Optional[I18nHTMLExtractor] = None

    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return None, [Issue("error", "IO_READ", f"Cannot read file: {e}", where=str(path))], None

    if path.suffix.lower() in {".html", ".htm"}:
        extractor = I18nHTMLExtractor()
        try:
            extractor.feed(raw)
        except Exception as e:
            issues.append(Issue("error", "HTML_PARSE", f"HTML parsing error: {e}", where=str(path)))
            return None, issues, extractor

        if not extractor.i18n_json_text:
            issues.append(Issue(
                "error", "NO_I18N_DATA",
                "Missing <script id=\"i18n-data\" type=\"application/json\"> payload.",
                where=str(path),
            ))
            return None, issues, extractor

        try:
            data = json.loads(extractor.i18n_json_text)
        except Exception as e:
            issues.append(Issue(
                "error", "JSON_PARSE",
                f"Cannot parse JSON from <script id=\"i18n-data\">: {e}",
                where=str(path),
            ))
            return None, issues, extractor

        if not isinstance(data, dict):
            issues.append(Issue(
                "error", "JSON_TYPE",
                "i18n-data JSON must be an object/dict at top level.",
                where=str(path),
            ))
            return None, issues, extractor

        return data, issues, extractor

    # JSON-only mode
    try:
        data = json.loads(raw)
    except Exception as e:
        issues.append(Issue("error", "JSON_PARSE", f"Cannot parse JSON: {e}", where=str(path)))
        return None, issues, None

    if not isinstance(data, dict):
        issues.append(Issue("error", "JSON_TYPE", "JSON must be an object/dict at top level.", where=str(path)))
        return None, issues, None

    return data, issues, None


def validate_schema(data: Dict[str, Any]) -> Tuple[str, List[str], List[Issue]]:
    issues: List[Issue] = []

    fallback = data.get("fallback") or "en"
    if not isinstance(fallback, str) or not fallback.strip():
        issues.append(Issue("error", "BAD_FALLBACK", "fallback must be a non-empty string."))
        fallback = "en"

    langs = data.get("langs")
    if langs is None:
        langs_list = [fallback]
        issues.append(Issue("warn", "NO_LANGS", "Missing langs; assuming [fallback]."))
    elif not isinstance(langs, list) or not all(isinstance(x, str) and x.strip() for x in langs):
        issues.append(Issue("error", "BAD_LANGS", "langs must be an array of non-empty strings."))
        langs_list = [fallback]
    else:
        langs_list = langs[:]  # type: ignore[assignment]

    if fallback not in langs_list:
        issues.append(Issue("warn", "FALLBACK_NOT_IN_LANGS", f"fallback '{fallback}' is not present in langs; adding it."))
        langs_list = [fallback] + [l for l in langs_list if l != fallback]

    # Ensure fallback bundle exists
    if not isinstance(data.get(fallback), dict):
        issues.append(Issue("error", "NO_FALLBACK_BUNDLE", f"Missing bundle object for fallback language '{fallback}'."))
    return fallback, langs_list, issues


def _bundle(data: Dict[str, Any], fallback: str, lang: str) -> Dict[str, Any]:
    # Mirrors JS getBundle(lang): DATA[lang] || DATA[fallback] || {}
    b = data.get(lang)
    if isinstance(b, dict):
        return b
    f = data.get(fallback)
    if isinstance(f, dict):
        return f
    return {}


def validate_bundle_keys(data: Dict[str, Any], fallback: str, langs: Sequence[str]) -> List[Issue]:
    issues: List[Issue] = []

    base = data.get(fallback) if isinstance(data.get(fallback), dict) else {}
    base_strings = (base.get("strings") if isinstance(base.get("strings"), dict) else {})  # type: ignore[assignment]
    base_parts = (base.get("parts") if isinstance(base.get("parts"), dict) else {})  # type: ignore[assignment]
    base_links = (base.get("links") if isinstance(base.get("links"), dict) else {})  # type: ignore[assignment]

    base_string_keys = set(base_strings.keys())
    base_parts_keys = set(base_parts.keys())
    base_link_keys = set(base_links.keys())

    for lang in langs:
        b = data.get(lang)
        if not isinstance(b, dict):
            issues.append(Issue("warn", "MISSING_LANG_BUNDLE", f"Missing bundle for lang '{lang}' (will fall back to '{fallback}')."))
            continue

        for group, base_keys in [("strings", base_string_keys), ("parts", base_parts_keys), ("links", base_link_keys)]:
            g = b.get(group)
            if g is None:
                # It's ok-ish (JS will fall back), but warn
                issues.append(Issue("warn", "MISSING_GROUP", f"Lang '{lang}' has no '{group}' object; will fall back to '{fallback}'."))
                continue
            if not isinstance(g, dict):
                issues.append(Issue("error", "BAD_GROUP_TYPE", f"Lang '{lang}' '{group}' must be an object/dict."))
                continue

            missing = sorted(k for k in base_keys if g.get(k) is None)
            if missing:
                issues.append(Issue(
                    "warn", "MISSING_KEYS",
                    f"Lang '{lang}' is missing {len(missing)} key(s) in '{group}' compared to fallback '{fallback}'. "
                    f"Example(s): {', '.join(missing[:6])}{'…' if len(missing) > 6 else ''}",
                ))
    return issues


def validate_html_references(
    data: Dict[str, Any],
    fallback: str,
    langs: Sequence[str],
    extractor: I18nHTMLExtractor,
    *,
    strict_attrs: bool = False,
) -> List[Issue]:
    issues: List[Issue] = []
    base = _bundle(data, fallback, fallback)

    strings = base.get("strings") if isinstance(base.get("strings"), dict) else {}
    parts = base.get("parts") if isinstance(base.get("parts"), dict) else {}
    links = base.get("links") if isinstance(base.get("links"), dict) else {}

    # data-i18n
    for key, lineno in extractor.data_i18n_keys:
        if not isinstance(strings, dict) or strings.get(key) is None:
            issues.append(Issue(
                "error", "MISSING_STRING",
                f"HTML references missing string key '{key}' via data-i18n (fallback '{fallback}').",
                where=f"line {lineno}",
            ))

    # data-i18n-parts
    for key, lineno in extractor.data_i18n_parts_keys:
        if not isinstance(parts, dict) or parts.get(key) is None:
            issues.append(Issue(
                "error", "MISSING_PARTS",
                f"HTML references missing parts key '{key}' via data-i18n-parts (fallback '{fallback}').",
                where=f"line {lineno}",
            ))

    # data-i18n-attr
    for attr, key, lineno in extractor.data_i18n_attr_pairs:
        in_links = isinstance(links, dict) and links.get(key) is not None
        in_strings = isinstance(strings, dict) and strings.get(key) is not None
        if not (in_links or in_strings):
            issues.append(Issue(
                "error", "MISSING_ATTR_KEY",
                f"HTML references missing key '{key}' for attribute '{attr}' via data-i18n-attr "
                f"(expected in links or strings of fallback '{fallback}').",
                where=f"line {lineno}",
            ))
        else:
            # Convention: URL-ish attrs should point to links
            if strict_attrs:
                if attr.lower() in URLISH_ATTRS and not in_links:
                    issues.append(Issue(
                        "error", "ATTR_KEY_NOT_IN_LINKS",
                        f"Attribute '{attr}' references key '{key}', but it's not in links['{key}'] (strict mode).",
                        where=f"line {lineno}",
                    ))
            else:
                if attr.lower() in URLISH_ATTRS and not in_links:
                    issues.append(Issue(
                        "warn", "ATTR_KEY_NOT_IN_LINKS",
                        f"Convention: attribute '{attr}' should typically use links['{key}'], but key is found in strings (or only in strings).",
                        where=f"line {lineno}",
                    ))

    # Template overrides: expect ids ov-{lang}-{name}
    template_ids = {tid for tid, _ in extractor.template_ids}
    override_names = {n for n, _ in extractor.override_names}

    for name in sorted(override_names):
        found_any = False
        for lang in langs:
            tid = f"ov-{lang}-{name}"
            if tid in template_ids:
                found_any = True
            else:
                # Not strictly required, so warn only
                issues.append(Issue(
                    "warn", "MISSING_OVERRIDE_TEMPLATE",
                    f"Missing <template id=\"{tid}\"> for override '{name}' (lang '{lang}').",
                ))
        if not found_any:
            issues.append(Issue(
                "warn", "OVERRIDE_WITHOUT_TEMPLATES",
                f"Found host with data-override='{name}' but no matching ov-{{lang}}-{name} templates for any configured lang.",
            ))

    return issues


def validate_shared_section(data: Dict[str, Any], fallback: str) -> List[Issue]:
    """
    Validates the 'shared' section schema used in the reference file:
      shared.rules[].{titleKey, bodyKey?, introKey?, bulletsKeys?, notePartsKey?}
      shared.checklistKeys[]
    """
    issues: List[Issue] = []
    base = _bundle(data, fallback, fallback)

    strings = base.get("strings") if isinstance(base.get("strings"), dict) else {}
    parts = base.get("parts") if isinstance(base.get("parts"), dict) else {}

    shared = data.get("shared")
    if shared is None:
        return issues
    if not isinstance(shared, dict):
        issues.append(Issue("error", "BAD_SHARED", "shared must be an object/dict."))
        return issues

    rules = shared.get("rules")
    if rules is not None:
        if not isinstance(rules, list):
            issues.append(Issue("error", "BAD_SHARED_RULES", "shared.rules must be an array."))
        else:
            for i, r in enumerate(rules):
                if not isinstance(r, dict):
                    issues.append(Issue("error", "BAD_RULE_ITEM", f"shared.rules[{i}] must be an object."))
                    continue
                for field in ("titleKey", "bodyKey", "introKey"):
                    if field in r and r[field] is not None:
                        if not isinstance(r[field], str):
                            issues.append(Issue("error", "BAD_RULE_FIELD", f"shared.rules[{i}].{field} must be a string."))
                            continue
                        k = r[field]
                        if isinstance(strings, dict) and strings.get(k) is None:
                            issues.append(Issue("error", "MISSING_STRING", f"shared.rules[{i}].{field} references missing string key '{k}'."))

                if "bulletsKeys" in r and r["bulletsKeys"] is not None:
                    bk = r["bulletsKeys"]
                    if not isinstance(bk, list) or not all(isinstance(x, str) for x in bk):
                        issues.append(Issue("error", "BAD_BULLETS_KEYS", f"shared.rules[{i}].bulletsKeys must be an array of strings."))
                    else:
                        for k in bk:
                            if isinstance(strings, dict) and strings.get(k) is None:
                                issues.append(Issue("error", "MISSING_STRING", f"shared.rules[{i}].bulletsKeys references missing string key '{k}'."))

                if "notePartsKey" in r and r["notePartsKey"] is not None:
                    nk = r["notePartsKey"]
                    if not isinstance(nk, str):
                        issues.append(Issue("error", "BAD_NOTE_PARTS_KEY", f"shared.rules[{i}].notePartsKey must be a string."))
                    else:
                        if isinstance(parts, dict) and parts.get(nk) is None:
                            issues.append(Issue("error", "MISSING_PARTS", f"shared.rules[{i}].notePartsKey references missing parts key '{nk}'."))

    checklist = shared.get("checklistKeys")
    if checklist is not None:
        if not isinstance(checklist, list) or not all(isinstance(x, str) for x in checklist):
            issues.append(Issue("error", "BAD_CHECKLIST_KEYS", "shared.checklistKeys must be an array of strings."))
        else:
            for k in checklist:
                if isinstance(strings, dict) and strings.get(k) is None:
                    issues.append(Issue("error", "MISSING_STRING", f"shared.checklistKeys references missing string key '{k}'."))

    return issues


def validate_parts_tokens(data: Dict[str, Any], fallback: str, langs: Sequence[str]) -> List[Issue]:
    issues: List[Issue] = []
    allowed = {"text", "b", "i", "code", "pill", "br", "date", "num", "money", "a"}

    base_bundle = _bundle(data, fallback, fallback)
    base_strings = base_bundle.get("strings") if isinstance(base_bundle.get("strings"), dict) else {}
    base_links = base_bundle.get("links") if isinstance(base_bundle.get("links"), dict) else {}

    for lang in langs:
        b = _bundle(data, fallback, lang)
        parts = b.get("parts")
        if parts is None:
            continue
        if not isinstance(parts, dict):
            issues.append(Issue("error", "BAD_PARTS_TYPE", f"Lang '{lang}' parts must be an object/dict."))
            continue

        for key, arr in parts.items():
            if not isinstance(arr, list):
                issues.append(Issue("error", "BAD_PARTS_VALUE", f"Lang '{lang}' parts['{key}'] must be an array."))
                continue
            for j, tok in enumerate(arr):
                where = f"parts[{lang}].{key}[{j}]"
                if not isinstance(tok, dict):
                    issues.append(Issue("error", "BAD_TOKEN", f"{where} must be an object.", where=where))
                    continue
                t = tok.get("t")
                if t not in allowed:
                    issues.append(Issue("error", "BAD_TOKEN_TYPE", f"{where} has unsupported token type t='{t}'.", where=where))
                    continue

                # Common optional flags
                for flag in ("b", "i"):
                    if flag in tok and not isinstance(tok[flag], bool):
                        issues.append(Issue("warn", "BAD_TOKEN_FLAG", f"{where}.{flag} should be boolean.", where=where))

                if t in {"text", "b", "i", "code", "pill"}:
                    if "v" not in tok:
                        issues.append(Issue("error", "MISSING_V", f"{where} token '{t}' must have field 'v'.", where=where))
                    # allow any scalar; renderer does String()
                elif t == "br":
                    # nothing required
                    pass
                elif t == "date":
                    iso = tok.get("iso")
                    if not isinstance(iso, str) or not iso.strip():
                        issues.append(Issue("error", "MISSING_ISO", f"{where} date token must have 'iso' string.", where=where))
                    elif not ISO_DATE_RE.match(iso.strip()):
                        issues.append(Issue("warn", "BAD_ISO_FORMAT", f"{where} date iso '{iso}' is not YYYY-MM-DD.", where=where))
                elif t == "num":
                    v = tok.get("v")
                    if not _is_number(v):
                        issues.append(Issue("warn", "BAD_NUM", f"{where} num token should have numeric v (canonical). Got: {type(v).__name__}.", where=where))
                elif t == "money":
                    v = tok.get("v")
                    cur = tok.get("currency")
                    if not _is_number(v):
                        issues.append(Issue("warn", "BAD_MONEY_VALUE", f"{where} money token should have numeric v. Got: {type(v).__name__}.", where=where))
                    if cur is not None and (not isinstance(cur, str) or not CURRENCY_RE.match(cur.strip().upper())):
                        issues.append(Issue("warn", "BAD_CURRENCY", f"{where} currency should look like 'USD', 'PLN', ... Got: {cur!r}.", where=where))
                elif t == "a":
                    href_key = tok.get("hrefKey")
                    href = tok.get("href")
                    label_key = tok.get("labelKey")
                    label = tok.get("label")

                    if href_key is None and href is None:
                        issues.append(Issue("warn", "MISSING_HREF", f"{where} link token should have hrefKey or href.", where=where))
                    if label_key is None and label is None:
                        issues.append(Issue("warn", "MISSING_LABEL", f"{where} link token should have labelKey or label.", where=where))

                    if isinstance(href_key, str):
                        if isinstance(base_links, dict) and base_links.get(href_key) is None:
                            issues.append(Issue("warn", "MISSING_LINK_KEY", f"{where} hrefKey '{href_key}' not found in fallback links.", where=where))
                    if isinstance(label_key, str):
                        if isinstance(base_strings, dict) and base_strings.get(label_key) is None:
                            issues.append(Issue("warn", "MISSING_LABEL_KEY", f"{where} labelKey '{label_key}' not found in fallback strings.", where=where))

    return issues


def run_validation(
    path: Path,
    *,
    strict_attrs: bool = False,
    validate_shared: bool = True,
    validate_parts: bool = True,
) -> Tuple[List[Issue], Optional[I18nHTMLExtractor]]:
    data, load_issues, extractor = load_data_from_file(path)
    if data is None:
        return load_issues, extractor

    fallback, langs, schema_issues = validate_schema(data)
    issues: List[Issue] = []
    issues.extend(load_issues)
    issues.extend(schema_issues)

    issues.extend(validate_bundle_keys(data, fallback, langs))

    if extractor is not None:
        issues.extend(validate_html_references(data, fallback, langs, extractor, strict_attrs=strict_attrs))

    if validate_shared:
        issues.extend(validate_shared_section(data, fallback))

    if validate_parts:
        issues.extend(validate_parts_tokens(data, fallback, langs))

    return issues, extractor


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Validate KKR single-file i18n micro-framework HTML/JSON.")
    p.add_argument("file", type=str, help="Path to HTML file (with <script id='i18n-data'>) or JSON payload file.")
    p.add_argument("--strict-attrs", action="store_true", help="Treat URL-ish attr keys not found in links as errors.")
    p.add_argument("--no-shared", action="store_true", help="Skip validating the optional 'shared' schema.")
    p.add_argument("--no-parts", action="store_true", help="Skip validating parts token structure.")
    p.add_argument("--json", dest="json_out", action="store_true", help="Print machine-readable JSON report.")
    p.add_argument("--fail-on-warn", action="store_true", help="Exit with code 1 if there are warnings as well.")
    args = p.parse_args(argv)

    path = Path(args.file)
    if not path.exists():
        print(f"ERROR: file not found: {path}", file=sys.stderr)
        return 2

    issues, _ = run_validation(
        path,
        strict_attrs=args.strict_attrs,
        validate_shared=not args.no_shared,
        validate_parts=not args.no_parts,
    )

    errors = [i for i in issues if i.severity == "error"]
    warns = [i for i in issues if i.severity == "warn"]

    if args.json_out:
        payload = {
            "file": str(path),
            "errors": [e.to_json() for e in errors],
            "warnings": [w.to_json() for w in warns],
            "summary": {"error_count": len(errors), "warning_count": len(warns)},
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"File: {path}")
        print(f"Errors: {len(errors)} | Warnings: {len(warns)}")
        if issues:
            print("-" * 72)
        for i in issues:
            loc = f" [{i.where}]" if i.where else ""
            print(f"{i.severity.upper():5} {i.code:20} {i.message}{loc}")

    if errors:
        return 1
    if args.fail_on_warn and warns:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
