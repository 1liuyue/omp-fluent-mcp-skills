"""Shared print checks and export for solution and study figures."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from ..security import atomic_copy_file, atomic_write_text, resolve_confined_path
from ..store import sha256_file
from ..verdicts import MECHANICAL_MAX_VERDICT
from .audit import check_image_content, check_text_bbox_collisions
from .mpl_helpers import collect_text_bboxes

DIRECTORY = 'result/figures'
MANIFEST = DIRECTORY + '/figure_manifest.json'


def diagnostic_grant(store):
    """Caller-supplied recipes, callbacks and screenshots cannot attest a frozen field."""
    if not store.db_path.is_file():
        return None
    if store.get_kv('spec_snapshot_sha256') or store.verify_spec_snapshot_integrity().get('anchored'):
        raise ValueError('verified_solution_renderer_required')
    grant = store.get_active_grant()
    if grant:
        store.verify_execution_interval(grant['grant_id'], ['deliver'])
        return grant['grant_id']
    return None


def _prior_entries(store):
    path = resolve_confined_path(store.run_dir / MANIFEST, [store.run_dir])
    if not path.is_file():
        return [], {}
    records = {}
    if store.db_path.is_file():
        from ..store._publication import verified_group
        group = verified_group(store, 'figures')
        files = group['files'] if group else store.list_artifacts()
        records = {a['rel_path']: a for a in files if not a.get('pruned')}
        if records.get(MANIFEST, {}).get('sha256') != sha256_file(path):
            raise ValueError('manifest_integrity')
    return json.loads(path.read_bytes())['figures'], records


def stage_json(store, pub, rel, role, payload, *, producer=None):
    """A file with substituted content must not become the digest authority for itself."""
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + '\n'
    root = pub.stage if pub is not None else store.run_dir
    path = resolve_confined_path(root / rel, [root])
    atomic_write_text(path, text)
    if pub is None:
        return sha256_file(path)
    expected = hashlib.sha256(text.encode('utf-8')).hexdigest()
    return pub.add(rel, role, producer=producer, expected_sha256=expected)['sha256']


def stage_manifest(store, pub, entries, *, study=False, previous=None, replace_all=False):
    """A new version owns every file it references, including retained figure IDs."""
    producer = 'render_worker'
    if not study:
        prior, records = previous if previous is not None else _prior_entries(store)
        producer = records.get(MANIFEST, {}).get('producer', 'render_worker' if entries[0]['outputs'] else 'figure_render')
        replacing = {e['figure_id'] for e in entries}
        retained = [e if 'outputs' in e else dict(e, legacy=True)
                    for e in prior if not replace_all and e['figure_id'] not in replacing]
        if pub is not None:
            for entry in retained:
                for name, sha in entry.get('supplement_sha256', {}).items():
                    rel = DIRECTORY + '/' + name
                    pub.add(rel, 'figure_supplement', producer='render_worker', expected_sha256=sha,
                            path=store.run_dir / rel)
                for key in ('recipe', 'image', 'pdf', 'svg'):
                    if not entry.get(key + '_rel_path'):
                        continue
                    rel = DIRECTORY + '/' + entry[key + '_rel_path']
                    old = records.get(rel)
                    if (not old or old['sha256'] != entry[key + '_sha256']
                            or old['role'] != 'figure_' + key or old['producer'] not in ('figure_render', 'render_worker')):
                        raise ValueError('unregistered_figure_artifact')
                    pub.add(rel, old['role'], producer=old['producer'], expected_sha256=old['sha256'],
                            path=store.run_dir / rel)
        entries = retained + entries
    if len({e['figure_id'].casefold() for e in entries}) != len(entries):
        raise ValueError('duplicate_figure_id')
    data = dict(schema_version=2, run_id=store.run_dir.name, figures=entries,
                kind='study' if study else 'figures')
    stage_json(store, pub, MANIFEST, 'figure_manifest', data, producer=producer)


def stage_entry(store, pub, recipe, *, producer, png=None, qc=None):
    """Bind the recipe to exactly these exported bytes, not just to a file name."""
    from .renderer import _FIGURE_ID_RE
    key = recipe['figure_id']
    if not _FIGURE_ID_RE.fullmatch(key) or '..' in key:
        raise ValueError('invalid_figure_id')
    entry = {k: recipe[k] for k in ('figure_id', 'template', 'source_field', 'unit', 'data_sha256',
             'shared_colorbar_range', 'preset', 'field_display', 'solution_sha256', 'case_sha256') if k in recipe}
    for name in ('measurement_version', 'intent_sha256', 'plan_sha256', 'supplement_sha256', 'execution_sha256',
                 'products', 'analysis_sha256'):
        if name in recipe:
            entry[name] = recipe[name]
    entry.update(renderer=recipe['resolved_backend'], run_id=store.run_dir.name, outputs={})
    directory = store.run_dir / DIRECTORY
    if png is not None:
        from ..utils import utc_now_iso
        entry.update(qc_verdict=qc['verdict'], rendered_utc=utc_now_iso())
        formats = recipe.get('print_qc', {}).get('formats', ['png'])
        for fmt in formats:
            if fmt == 'tiff':
                continue
            label = {'png': 'image', 'pdf': 'pdf', 'svg': 'svg'}[fmt]
            source = png if fmt == 'png' else png.with_suffix('.' + fmt)
            name = f'single/{key}.{fmt}'
            if pub is None:
                atomic_copy_file(source, directory / name)
                sha = sha256_file(directory / name)
            else:
                rel = DIRECTORY + '/' + name
                target = pub.stage / rel
                if source != target:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    atomic_copy_file(source, target)
                sha = pub.add(rel, 'figure_' + label, producer='render_worker')['sha256']
            entry[label + '_rel_path'] = name
            entry[label + '_sha256'] = entry['outputs'][label] = sha
    recipe = dict(recipe, outputs=entry['outputs'], run_id=store.run_dir.name)
    name = key + '.recipe.json'
    sha = stage_json(store, pub, DIRECTORY + '/' + name, 'figure_recipe', recipe, producer=producer)
    entry.update(recipe_rel_path=name, recipe_sha256=sha)
    return entry


def rendered(store, entry, recipe, qc):
    directory = store.run_dir / DIRECTORY
    return dict(status='rendered', image_rendered=True, figure_id=entry['figure_id'], verdict=qc['verdict'],
                image_sha256=entry['image_sha256'], recipe_path=str(directory / entry['recipe_rel_path']),
                image_path=str(directory / entry['image_rel_path']), manifest_path=str(store.run_dir / MANIFEST),
                pdf_path=str(directory / entry['pdf_rel_path']) if 'pdf_rel_path' in entry else None,
                svg_path=str(directory / entry['svg_rel_path']) if 'svg_rel_path' in entry else None,
                print_qc=recipe.get('print_qc'), field_display=recipe.get('field_display'), qc=qc)


def inspect_print(png: Path, spec: dict) -> dict:
    """Check actual PNG dimensions and PDF page, embedded font programs and selectable text."""
    import pymupdf
    from PIL import Image

    with Image.open(png) as image:
        pixels = image.size
        dpi = image.info.get("dpi")
        if not dpi or any(abs(d - spec["dpi"]) > 0.1 for d in dpi):
            raise ValueError("PNG resolution does not match preset")
        image.verify()
    with pymupdf.open(png.with_suffix(".pdf")) as doc:
        if len(doc) != 1:
            raise ValueError("Expected a single PDF page")
        page = doc[0]
        width_mm = page.rect.width * 25.4 / 72
        if (abs(width_mm - spec["width_mm"]) > .05 or
                any(abs(px - pt * spec["dpi"] / 72) > 1.1
                    for px, pt in zip(pixels, (page.rect.width, page.rect.height)))):
            raise ValueError("Print dimensions do not match preset")
        fonts = page.get_fonts()
        if not fonts or any(f[2] == "Type3" or not doc.extract_font(f[0])[3] for f in fonts):
            raise ValueError("Missing embedded font or Type 3 font")
        spans = [span for block in page.get_text("dict", flags=0)["blocks"]
                 for line in block.get("lines", []) for span in line["spans"] if span["text"].strip()]
        if not spans or any("\ufffd" in s["text"] for s in spans):
            raise ValueError("Missing or undecodable PDF text")
        sizes = sorted({round(s["size"], 2) for s in spans})
        letters = spec.get("panel_letters") or {}
        expected_letters = list(letters.values())
        marked = [s for s in spans if s["text"].strip() in expected_letters and
                  abs(s["size"]-8) <= .1 and (s["flags"] & 16 or "bold" in s["font"].lower())
                  and not s["flags"] & 2]
        if sorted(s["text"].strip() for s in marked) != sorted(expected_letters):
            raise ValueError("VIZ_PANEL_LETTER_STYLE")
        ordinary = [s["size"] for s in spans if s not in marked]
        expected_sizes = [spec["font_size_pt"], *spec.get("panel_text_pt", {}).values()]
        if spec.get("journal") != "nature" and any(
                not any(abs(s-size) <= .1 for size in expected_sizes) for s in ordinary):
            raise ValueError(f"Unexpected point sizes in PDF: {sizes}")
        bitmap_dpi = []
        for info in page.get_image_info():
            a, b, c, d, *_ = info["transform"]
            if not (a*a+b*b and c*c+d*d):
                raise ValueError("VIZ_INVALID_BITMAP")
            bitmap_dpi.append(round(72*min(info["width"]/(a*a+b*b)**.5,
                                            info["height"]/(c*c+d*d)**.5), 2))
        if spec.get("journal") == "jfm" and bitmap_dpi and min(bitmap_dpi) < 299.5:
            raise ValueError(f"VIZ_RASTER_DPI {min(bitmap_dpi)}")
        height_mm = page.rect.height * 25.4 / 72
        widths = [round(d["width"], 4) for d in page.get_drawings()
                  if d.get("color") is not None and d.get("width") is not None]
        minimum = min(widths, default=None)
        maximum = max(widths, default=None)
        warnings = []
        if spec.get("journal") == "nature":
            for stroke in page.get_drawings():
                w = stroke.get("width")
                color = stroke.get("color")
                if color and w is not None and not .2499 <= w <= 1.0001:
                    warnings.append(dict(width_pt=round(w,4), bounds_pt=list(stroke["rect"]),
                                         category="white_outline" if min(color) > .98 else "unclassified"))
        journal = spec.get("journal")
        if height_mm > spec.get("max_height_mm", float("inf")) + .05:
            raise ValueError("VIZ_HEIGHT_EXCEEDED")
        if journal == "nature":
            if (height_mm > 170.05 or any(not 4.99 <= s <= 7.01 for s in ordinary)
                    or not (119.95 <= width_mm <= 136.05 or any(
                        abs(width_mm-target) <= .05 for target in (89, 183)))):
                raise ValueError("VIZ_JOURNAL_SIZE")
        limit = spec.get("minimum_line_pt")
        if limit and minimum is not None and minimum < limit:
            raise ValueError(f"VIZ_LINE_TOO_THIN {minimum} < {limit} pt")
    return dict(width_mm=round(width_mm, 2), height_mm=round(height_mm, 2),
                panel_letters=letters, ordinary_sizes_pt=sorted({round(x,2) for x in ordinary}),
                embedded_bitmap_dpi=bitmap_dpi,
                minimum_vector_line_pt=minimum, journal=journal,
                maximum_vector_line_pt=maximum, stroke_advisories=warnings,
                line_check="measured" if widths else "no_vector_strokes",
                raster_strokes="not_measured", preset=spec.get("preset"), png_pixels=list(pixels), dpi=round(dpi[0], 2),
                pdf_fonts=sorted({font[3] for font in fonts}), font_sizes_pt=sizes,
                font_substitutions=spec["font_substitutions"], formats=spec["export"])


def publish(store, figure, recipe, *, producer, field_axes=(), publication=None, study_entries=None):
    """Export directly to the publication's private stage; Study commits all pages together."""
    if publication is None:
        from ..store._publication import Publication
        with Publication(store, 'figures', producer, grant_id=diagnostic_grant(store),
                         dependencies={'diagnostic': True}) as pub:
            return publish(store, figure, recipe, producer=producer, field_axes=field_axes, publication=pub)
    from .render_worker import _load_rgb_array
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    spec = recipe["preset_spec"]
    key = recipe["figure_id"]
    figure.set_dpi(spec["dpi"])
    FigureCanvasAgg(figure)
    boxes, size = collect_text_bboxes(figure)
    qc = check_text_bbox_collisions(boxes, canvas_size=size)
    # When both axes label the lower-left endpoint, give the x labels an extra line.
    adjusted = False
    for i, ax in enumerate(figure.axes):
        if any(pair['a'].startswith(f'ax{i}_x_tick_') and pair['b'].startswith(f'ax{i}_y_tick_')
               for pair in qc['collisions']):
            ax.tick_params(axis='x', pad=spec['font_size_pt'])
            adjusted = True
    if adjusted:
        boxes, size = collect_text_bboxes(figure)
        qc = check_text_bbox_collisions(boxes, canvas_size=size)
    if qc["verdict"] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError(f"Print layout failed: {qc}")
    recipe["text_qc"] = qc
    figure.set_layout_engine("none")
    rgb = np.asarray(figure.canvas.buffer_rgba())[:, :, :3]
    coverage = []
    for ax in field_axes:
        x0, y0, x1, y1 = map(round, ax.bbox.extents)
        # Exclude the frame. A physically uniform field may still be a valid coloured panel.
        inset = min(round(spec["dpi"] / 72), min(x1 - x0, y1 - y0) // 5)
        region = rgb[::-1][y0+inset:y1-inset, x0+inset:x1-inset]
        if not region.size or not np.any(region < 250):
            raise ValueError("Blank field panel")
        coverage.append(round(float(np.mean(np.any(region < 250, axis=2))), 6))
    recipe["field_ink_fraction"] = coverage

    png = resolve_confined_path(publication.stage / DIRECTORY / 'single' / f'{key}.png', [publication.stage])
    png.parent.mkdir(parents=True, exist_ok=True)
    for fmt in spec['export']:
        figure.savefig(png.with_suffix('.' + fmt), dpi=spec['dpi'])
    recipe['print_qc'] = inspect_print(png, spec)
    pixels = _load_rgb_array(png)
    if pixels is None:
        raise ValueError('pillow_not_installed_for_pixel_qc')
    qc = check_image_content(pixels)
    if qc['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('figure_qc_failed')
    entry = stage_entry(store, publication, recipe, producer=producer, png=png, qc=qc)
    result = rendered(store, entry, recipe, qc)
    if study_entries is not None:
        study_entries.append(entry)
    else:
        stage_manifest(store, publication, [entry])
        result['artifacts'] = publication.commit()
    return result
