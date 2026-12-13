"""Refresh the static Open Library preset from the current backend scenario."""
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from maslab.web import preset_bundle


def build():
    bundle = preset_bundle()
    destination = ROOT / 'frontend/builder/presets/openlibrary'
    destination.mkdir(parents=True, exist_ok=True)
    for name in bundle['files']:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / 'scenarios/openlibrary_sampled' / name).read_bytes())
    (destination / 'manifest.json').write_text(json.dumps(bundle, ensure_ascii=False) + '\n')
    print(f"Updated frontend preset: {len(bundle['files'])} files")


if __name__ == '__main__':
    build()
