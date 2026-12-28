"""Render reviewable Kubernetes JSON (valid YAML) without contacting a cluster.

    python scripts/render.py elemental --output generated/elemental.json
    python scripts/render.py workload  --output generated/workload.json

Most operators should use prepare.py, which checks every input and version together.
The rendering itself lives in render_cluster.py and render_workload.py.
"""
import argparse
import json
from pathlib import Path

from render_cluster import elemental
from render_workload import inventory_check, release_annotations, workload

__all__ = ['elemental', 'workload', 'inventory_check', 'release_annotations']
ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = {'workload': 'site.json', 'elemental': 'elemental.json'}


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=['workload', 'elemental'])
    parser.add_argument('--config', type=Path)
    parser.add_argument('--inventory', type=Path, default=ROOT / 'config' / 'model-files.json')
    parser.add_argument('--output', type=Path, required=True, help='New file; never overwritten')
    args = parser.parse_args()
    config_path = args.config or ROOT / 'config' / DEFAULT_CONFIG[args.mode]
    try:
        config = json.loads(config_path.read_text(encoding='utf-8-sig'))
        if args.mode == 'workload':
            items = workload(config, json.loads(args.inventory.read_text(encoding='utf-8-sig')))
        else:
            items = elemental(config)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open('x', encoding='utf-8') as stream:
            json.dump({'apiVersion': 'v1', 'kind': 'List', 'items': items}, stream, indent=2)
        print(f'Rendered {len(items)} objects; no cluster contacted')
    except (ValueError, KeyError, OSError, TypeError, AttributeError) as error:
        parser.exit(2, f'Render blocked: {error}\n')


if __name__ == '__main__':
    main()
