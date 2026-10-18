"""Reproduce unchanged rectangular crops from the user's Speedy Start Guide.
Run: uv run --with pymupdf python sources/extract-assets.py
No drawing, retouching, recolouring, or generative reconstruction is performed.
"""
from pathlib import Path
import hashlib
import json
import shutil
import pymupdf as fitz

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path('/Users/artfaal/Downloads/Panda.pdf')
LOCAL = ROOT / 'sources/panda-user-photos.pdf'
if not LOCAL.exists():
    shutil.copy2(SOURCE, LOCAL)
doc = fitz.open(LOCAL)
page = doc[0]
# Coordinates measured against the reviewed 1240 x 2048 preview of PDF page 1.
regions = {
    'step-1-measure': (35, 480, 395, 765),
    'step-2-rinse': (440, 470, 810, 790),
    'step-3-water': (865, 535, 1140, 770),
    'step-4-menu': (40, 1230, 405, 1515),
    'step-5-start': (435, 1245, 795, 1520),
}
manifest = []
for name, xyxy in regions.items():
    clip = fitz.Rect(xyxy[0]/1240*page.rect.width, xyxy[1]/2048*page.rect.height,
                     xyxy[2]/1240*page.rect.width, xyxy[3]/2048*page.rect.height)
    path = ROOT / 'prototype/assets' / f'{name}.png'
    pix = page.get_pixmap(matrix=fitz.Matrix(1, 1), clip=clip, alpha=False)
    pix.save(path)
    manifest.append({'asset': str(path.relative_to(ROOT)), 'source': str(LOCAL.relative_to(ROOT)),
      'source_sha256': hashlib.sha256(LOCAL.read_bytes()).hexdigest(),
      'pdf_page_1_based': 1, 'printed_page': 'Speedy Start Guide (unnumbered)',
      'region_preview_1240x2048': xyxy, 'clip_pdf_points': list(clip),
      'dimensions_px': [pix.width, pix.height],
      'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
      'method': 'PyMuPDF rectangular crop/render, 72 dpi, RGB, no retouching'})
(ROOT / 'sources/asset-origins.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n')
print('Extracted', len(manifest), 'original illustrations')
# Clean manual schematics, optional quality references for prototype layout.
for name, pdf_name, page_index, region in [
    ('panel-original', 'panda-official-2021.pdf', 7, (76, 88, 518, 352)),
    ('appliance-original', 'panda-official-2024.pdf', 6, (80, 197, 510, 490)),
]:
    source_path = ROOT / 'sources' / pdf_name
    manual = fitz.open(source_path)
    destination = 'sources' if name == 'appliance-original' else 'prototype/assets'
    path = ROOT / destination / f'{name}.png'
    pix = manual[page_index].get_pixmap(matrix=fitz.Matrix(2, 2), clip=fitz.Rect(region), alpha=False)
    pix.save(path)
    manifest.append({'asset': str(path.relative_to(ROOT)), 'source': str(source_path.relative_to(ROOT)),
        'source_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest(),
        'pdf_page_1_based': page_index+1, 'printed_page': page_index,
        'clip_pdf_points': region, 'dimensions_px': [pix.width, pix.height],
        'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
        'method': 'PyMuPDF rectangular crop/render, 144 dpi, RGB, no retouching'})
(ROOT / 'sources/asset-origins.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n')
