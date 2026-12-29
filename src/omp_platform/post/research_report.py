"""Traceable research report builder with cross-format quantitative consistency checks.

Markdown is the canonical machine-checked text. DOCX and PDF exports are generated
only after all cited values equal the hash-verified observation set. Every report
is mechanical evidence and never asserts Physical PASS.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
import re
import zipfile
from xml.etree import ElementTree as ET

from ..security import atomic_write_text, resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.engineering import FIELDS
from ..tx.spec_compiler import _unique_fields
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .report import build_offline_report, check_report_sync
from .solve_evidence import evidence_check

MARKER = re.compile(r'⟦(?P<key>[a-zA-Z0-9_.-]+)⟧')
FORMATTED = re.compile(r'⟦(?P<key>[a-zA-Z0-9_.-]+)\|(?P<fmt>[^⟧]+)⟧')


def observation_dataset(run):
    store = RunStore(run)
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity['ok'] or not integrity.get('spec'):
        raise ValueError('unverified_spec_snapshot')
    spec = integrity['spec']
    check = evidence_check(store, spec)
    if check['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('run_evidence_incomplete:' + check.get('reason', check['verdict']))
    report = check['balance']
    entries = {}
    for role, row in report['regions'].items():
        for key in ('min_k', 'volume_average_k', 'max_k', 'volume_m3'):
            if key in row and row[key] is not None:
                entries[f'region.{role}.{key}'] = dict(value=row[key], unit='K' if key.endswith('_k') else 'm3', source='receipt')
        if role in report.get('source_power_w', {}) and report['source_power_w'][role] is not None:
            entries[f'source.{role}.power_w'] = dict(value=report['source_power_w'][role], unit='W', source='receipt')
    for role, pair in report.get('interfaces', {}).items():
        if 'into_a_w' in pair and pair['into_a_w'] is not None:
            entries[f'interface.{role}.into_a_w'] = dict(value=pair['into_a_w'], unit='W', source='receipt')
        if 'into_b_w' in pair and pair['into_b_w'] is not None:
            entries[f'interface.{role}.into_b_w'] = dict(value=pair['into_b_w'], unit='W', source='receipt')
    for name, value in report['observables'].items():
        if name in spec['metrics']:
            field = spec['metrics'][name]['field']
            if field not in FIELDS:
                raise ValueError('unknown_metric_field:' + field)
            unit = FIELDS[field]
        elif 'engineering' in spec and name in spec['engineering']['derived']:
            unit = spec['engineering']['derived'][name]['unit']
        else:
            raise ValueError('unknown_observable_unit:' + name)
        entries['metric.' + name] = dict(value=value, unit=unit, source='receipt')
    return dict(run_id=store.get_run_meta(flush_projections=False)['run_id'], run_dir=str(store.run_dir),
                spec_sha256=integrity['spec_sha256'], snapshot_sha256=integrity['snapshot_file_sha256'],
                receipt_sha256=report['source']['receipt_sha256'], verdict=check['verdict'],
                entries=entries, units_sorted=sorted({r['unit'] for r in entries.values()}))


def render_template(template, dataset):
    """Replace only explicit ⟦key|format⟧ placeholders; reject unknown keys and raw unknown units."""
    entries = dataset['entries']

    def subst(match):
        key = match.group('key')
        if key not in entries:
            raise ValueError('unbound_report_placeholder:' + key)
        fmt = match.group('fmt') or '.6g'
        try:
            text = format(entries[key]['value'], fmt)
        except (ValueError, OverflowError) as exc:
            raise ValueError('invalid_report_format:' + key) from exc
        if not text or 'nan' in text.lower() or 'inf' in text.lower():
            raise ValueError('nonfinite_report_value:' + key)
        return text

    rendered = FORMATTED.sub(subst, template)
    leftovers = sorted({m.group(0) for m in MARKER.finditer(rendered)})
    if leftovers:
        raise ValueError('bare_placeholder_without_format:' + str(leftovers))
    return rendered


def math_isclose(a, b, *, rel_tol=1e-4, abs_tol=1e-9):
    import math
    return math.isclose(a, b, rel_tol=rel_tol, abs_tol=abs_tol)


def _matches_rounded(n: str, target: float) -> bool:
    """Accept formatted precision that rounds to target (fixed-point or scientific)."""
    lower = n.lower()
    if 'e' in lower:
        mantissa = lower.split('e', 1)[0]
        decimals = len(mantissa.split('.', 1)[1]) if '.' in mantissa else 0
        try:
            return float(format(target, f'.{decimals}e')) == float(n)
        except (ValueError, OverflowError):
            return False
    decimals = len(n.split('.', 1)[1]) if '.' in n else 0
    try:
        return format(target, f'.{decimals}f') == n
    except (ValueError, OverflowError):
        return False


def _check_structured(items, dataset, where):
    errors = []
    for row in items:
        key, text = row['metric'], row['text']
        if key not in dataset['entries']:
            errors.append(dict(where=where, key=key, reason='unbound_metric'))
            continue
        matches = re.findall(r'(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(?:\s*(%))?', text)
        value = dataset['entries'][key]['value']
        ok = False
        for n, pct in matches:
            parsed = float(n)
            if math_isclose(parsed, value) or _matches_rounded(n, value):
                ok = True
                break
            if pct == '%' and abs(value) > 0 and (
                math_isclose(parsed, value * 100, rel_tol=1e-4) or _matches_rounded(n, value * 100)
            ):
                ok = True
                break
        if not ok:
            errors.append(dict(where=where, key=key, text=text, expected=value))
    return errors


def build_research_report(run, spec_path, out_dir, *, deliver_grant_check=True, template_text=None, fmt=None):
    """Build Chinese Markdown plus optional DOCX/PDF into an external report directory.

    When deliver_grant_check=True, a verified deliver Permission Grant on `run` is
    required before writing deliverables, matching L5 authority rules.
    """
    run = Path(run).resolve(strict=True)
    store = RunStore(run)
    if deliver_grant_check:
        if not store.allows_write('deliver') or store.has_unresolved_transactions():
            raise ValueError('deliver_grant_required')
    build_offline_report(run)
    sync = check_report_sync(run)
    if sync['status'] != 'ok':
        raise ValueError('evidence_report_out_of_sync')
    dataset = observation_dataset(run)
    cfg = json.loads(Path(spec_path).read_bytes(), object_pairs_hook=_unique_fields)
    target_dir = Path(out_dir).resolve()
    if target_dir == run or target_dir in run.parents or target_dir.name == 'inputs' or 'inputs' in [p.lower() for p in target_dir.parts]:
        raise ValueError('Reports must be written outside immutable inputs')
    target_dir.mkdir(parents=True, exist_ok=True)
    template = template_text if template_text is not None else cfg['body']
    rendered = render_template(template, dataset)
    checks = (_check_structured(cfg.get('tables', []), dataset, 'table')
              + _check_structured(cfg.get('captions', []), dataset, 'caption')
              + _check_structured(cfg.get('text_checks', []), dataset, 'text'))
    audit = dict(verdict=Verdict.FAIL.value if checks else MECHANICAL_MAX_VERDICT.value,
                 checked_provenance={k: dataset['receipt_sha256'] for k in dataset['entries']}, errors=checks)
    if audit['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('report_cross_content_mismatch:' + json.dumps(checks[:3], ensure_ascii=False))
    title = cfg.get('title', '数值仿真算例分析报告')
    disclaimer = ('机械证据一致性审计通过；离线报告审计上限为 `EVIDENCE-COMPLETE`，完整 `Physical PASS` 需通过客观门禁校验签发。\n\n'
                  + '\n'.join(f'- {k}: `{dataset["entries"][k]["value"]:.6g}` {dataset["entries"][k]["unit"]}' for k in sorted(cfg.get('summary_metrics', dataset['entries']))[:24] if k in dataset['entries']))
    markdown = f'# {title}\n\n> {disclaimer}\n\n' + rendered + '\n\n## 证据溯源\n\n' + f'- Run：`{dataset["run_id"]}`\n- 规格哈希：`{dataset["spec_sha256"]}`\n- 终解回执哈希：`{dataset["receipt_sha256"]}`\n'
    md_path = target_dir / 'research-report.md'
    atomic_write_text(md_path, markdown)
    manifest = dict(dataset=dataset, audit=audit, files={'research-report.md': sha256_file(md_path)}, formats=[])
    if fmt:
        for kind in fmt:
            if kind not in ('docx', 'pdf'):
                raise ValueError('Unsupported report format: ' + kind)
            if kind == 'docx':
                path = _write_docx(markdown, title, target_dir / 'research-report.docx')
            else:
                path = _write_pdf(markdown, title, target_dir / 'research-report.pdf')
            manifest['files'][path.name] = sha256_file(path)
            manifest['formats'].append(kind)
    atomic_write_text(target_dir / 'research-manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False))
    return manifest


def _write_docx(markdown, title, target):
    from docx import Document
    from docx.shared import Pt
    doc = Document()
    doc.styles['Normal'].font.name = 'Microsoft YaHei'
    doc.styles['Normal'].font.size = Pt(10.5)
    doc.add_heading(title, 0)
    in_code = False
    for line in markdown.splitlines():
        if line.startswith('```'):
            in_code = not in_code
            continue
        if line.startswith('# '):
            continue
        if in_code:
            doc.add_paragraph(line, style='Intense Quote')
        elif line.startswith('## '):
            doc.add_heading(line[3:].strip(), level=1)
        elif line.startswith('### '):
            doc.add_heading(line[4:].strip(), level=2)
        elif line.startswith('- '):
            doc.add_paragraph(line[2:].replace('`', ''), style='List Bullet')
        elif line.strip():
            doc.add_paragraph(line.replace('`', '').replace('**', ''))
    doc.save(str(target))
    return target


def _cjk_font_file():
    import os
    candidates = [os.environ.get('WINDIR', 'C:/Windows') + '/Fonts/simhei.ttf',
                  os.environ.get('WINDIR', 'C:/Windows') + '/Fonts/msyh.ttc',
                  '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
                  '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc']
    for path in candidates:
        if path and Path(path).is_file():
            return path
    raise ValueError('pdf_cjk_font_unavailable')


def _write_pdf(markdown, title, target):
    import pymupdf
    font_path = _cjk_font_file()
    font = pymupdf.Font(fontfile=font_path)
    doc = pymupdf.open()

    def wrap(text, size, width=499):
        rows, current = [], ''
        for ch in text:
            if font.text_length(current + ch, fontsize=size) > width:
                if current:
                    rows.append(current)
                current = '  ' + ch
            else:
                current += ch
        rows.append(current)
        return rows

    page = doc.new_page(width=595, height=842)
    page.insert_font(fontname='CJK', fontfile=font_path)
    y = 58
    for line in wrap(title, 16):
        page.insert_text((48, y), line, fontname='CJK', fontsize=16)
        y += 24
    y += 10
    for raw in markdown.splitlines():
        clean = raw.replace('`', '').replace('**', '')
        clean = re.sub(r'^#{1,3}\s+', '', clean)
        size = 12 if raw.startswith('#') else 10.5
        for row in wrap(clean, size):
            if y > 790:
                page = doc.new_page(width=595, height=842)
                page.insert_font(fontname='CJK', fontfile=font_path)
                y = 58
            page.insert_text((48, y), row, fontname='CJK', fontsize=size)
            y += size + 5.5
    doc.subset_fonts()
    doc.save(str(target), deflate=True)
    reopened = pymupdf.open(str(target))
    text = ''.join(page.get_text() for page in reopened)
    expected_tokens = [tok for tok in re.findall(r'\d+\.\d+', markdown)[:8]]
    if (not expected_tokens or any(tok not in text for tok in expected_tokens[:3])):
        raise ValueError('pdf_rendered_text_missing_expected_numbers')
    # Rasterize the saved PDF ourselves to catch font mapping/rendering failures.
    pix = reopened[0].get_pixmap(dpi=100)
    if pix.samples and max(pix.samples) - min(pix.samples) < 2:
        raise ValueError('pdf_rendered_page_blank')
    return target


def verify_artifact_bundle(out_dir, expected_formats=()):
    """Independent post-export audit: hashes, OpenXML integrity, and PDF text round-trip."""
    folder = Path(out_dir).resolve(strict=True)
    manifest_path = folder / 'research-manifest.json'
    manifest = json.loads(manifest_path.read_bytes(), object_pairs_hook=_unique_fields)
    if not isinstance(manifest, dict) or not isinstance(manifest.get('files'), dict):
        raise ValueError('invalid_research_manifest')
    files, formats = manifest['files'], manifest.get('formats')
    if not isinstance(formats, list) or any(fmt not in ('docx', 'pdf') for fmt in formats):
        raise ValueError('invalid_research_formats')
    errors = []
    if 'audit' in manifest:
        audit = manifest['audit']
        if (not isinstance(audit, dict) or audit.get('verdict') != MECHANICAL_MAX_VERDICT.value
                or audit.get('errors', []) != []):
            errors.append('content_audit_failed')
    for fmt in expected_formats:
        if fmt not in formats:
            errors.append(fmt + ':not_generated')
    for fmt in ('md', *formats):
        name = 'research-report.' + fmt
        if name not in files:
            errors.append(name + ':missing_registration')
    for name, digest in files.items():
        path = resolve_confined_path(folder / name, [folder], must_exist=False)
        if not path.is_file():
            errors.append(name + ':missing_file')
        elif sha256_file(path) != digest:
            errors.append(name + ':sha256_mismatch')
        elif name == 'research-report.md' and not path.read_text(encoding='utf-8').strip():
            errors.append(name + ':empty_report')
    docx_path = folder / 'research-report.docx'
    if docx_path.name in files and docx_path.is_file():
        try:
            with zipfile.ZipFile(docx_path) as zf:
                document = ET.fromstring(zf.read('word/document.xml'))
                ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
                if document.tag != ns + 'document' or not any(
                        (part.text or '').strip() for part in document.findall(f'{ns}body//{ns}t')):
                    errors.append('docx:invalid_or_empty_document')
        except (KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
            errors.append('docx:openxml_invalid:' + str(exc))
    pdf_path = folder / 'research-report.pdf'
    if pdf_path.name in files and pdf_path.is_file():
        import pymupdf
        try:
            with pymupdf.open(str(pdf_path)) as pdf:
                if len(pdf) < 1 or not ''.join(page.get_text() for page in pdf).strip():
                    errors.append('pdf:empty_or_nonextractable_text')
        except (pymupdf.FileDataError, RuntimeError):
            errors.append('pdf:invalid_document')
    return dict(verdict=Verdict.FAIL.value if errors else MECHANICAL_MAX_VERDICT.value, errors=errors, files=files)
