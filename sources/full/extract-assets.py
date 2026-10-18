"""Reproduce the full guide's unmodified original illustrations.

Run from the project root:
    uv run --with pymupdf python sources/full/extract-assets.py

Only site/assets and sources/full/asset-origins.json are written. The accepted
prototype and its source manifest are read-only. No image generation, labels,
retouching, or reconstruction is performed.
"""
from pathlib import Path
import hashlib
import json
import shutil

import pymupdf as fitz

ROOT = Path(__file__).resolve().parents[2]
DESTINATION = ROOT / "site/assets"
MANIFEST = ROOT / "sources/full/asset-origins.json"
NEW_SOURCE = ROOT / "sources/panda-official-2024.pdf"
NEW_SOURCE_SHA = "7d2613ea1d787e063d0ae56ef5a761e6e55d338211e6a82cba9d033d715c653a"
SOURCE_URLS = {
    "sources/panda-user-photos.pdf": "User-supplied /Users/artfaal/Downloads/Panda.pdf",
    "sources/panda-official-2021.pdf": "https://yum-asia.com/wp-content/uploads/sites/4/2021/07/Panda-YUM-EN06-Manual-EN.pdf",
    "sources/panda-official-2024.pdf": "https://yum-asia.com/uk/wp-content/uploads/sites/3/2024/11/Panda-YUM-EN06-Manual-EN.pdf",
}
# PDF coordinates in points (72 per inch), page indices are zero-based.
# Whole original drawings, including their labels and arrows, are preserved.
REGIONS = (
    ("inner-lid-original", 17, (77, 578, 251, 710)),
    ("steam-cap-original", 18, (72, 292, 226, 406)),
    ("condensation-collector-original", 18, (434, 420, 535, 506)),
    ("water-level-original", 12, (66, 191, 280, 329)),
)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    old_manifest = json.loads((ROOT / "sources/asset-origins.json").read_text())
    assert len(old_manifest) == 7, "Expected six accepted prototype illustrations and the appliance drawing"
    assert sha256(NEW_SOURCE) == NEW_SOURCE_SHA, "Official source changed; review crop coordinates first"
    # Verify all copy inputs before writing output.
    for entry in old_manifest:
        assert sha256(ROOT / entry["source"]) == entry["source_sha256"], entry["source"]
        assert sha256(ROOT / entry["asset"]) == entry["sha256"], entry["asset"]
    DESTINATION.mkdir(parents=True, exist_ok=True)
    manifest = []
    for original in old_manifest:
        entry = dict(original)
        source_image = ROOT / original["asset"]
        target = DESTINATION / source_image.name
        shutil.copyfile(source_image, target)
        entry["asset"] = str(target.relative_to(ROOT))
        entry["copied_from"] = original["asset"]
        entry["source_url"] = SOURCE_URLS[entry["source"]]
        entry["copy_method"] = "Byte-for-byte copy; original extraction metadata retained"
        assert sha256(target) == entry["sha256"]
        manifest.append(entry)

    with fitz.open(NEW_SOURCE) as document:
        for name, page_index, coordinates in REGIONS:
            page = document[page_index]
            clip = fitz.Rect(coordinates)
            target = DESTINATION / f"{name}.png"
            pixmap = page.get_pixmap(matrix=fitz.Matrix(3, 3), clip=clip, alpha=False)
            pixmap.save(target)
            manifest.append({
                "asset": str(target.relative_to(ROOT)),
                "source": str(NEW_SOURCE.relative_to(ROOT)),
                "source_url": SOURCE_URLS[str(NEW_SOURCE.relative_to(ROOT))],
                "source_sha256": NEW_SOURCE_SHA,
                "pdf_page_1_based": page_index + 1,
                "printed_page": page_index,
                "clip_pdf_points": list(coordinates),
                "dimensions_px": [pixmap.width, pixmap.height],
                "sha256": sha256(target),
                "method": "PyMuPDF rectangular crop/render, 216 dpi, RGB, no retouching",
                "source_image_tiles": [
                    {"xref": item["xref"], "bbox_pdf_points": list(item["bbox"]),
                     "native_dimensions_px": [item["width"], item["height"]]}
                    for item in page.get_image_info(xrefs=True)
                    if not (fitz.Rect(item["bbox"]) & clip).is_empty
                ],
            })
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(f"Prepared {len(manifest)} original illustrations; manifest: {MANIFEST.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
