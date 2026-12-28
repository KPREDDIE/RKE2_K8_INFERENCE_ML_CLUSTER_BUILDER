"""Check every site input together, then optionally create a review bundle.

    python scripts/prepare.py --check                                  # demo profile
    python scripts/prepare.py --check --config-dir config/fleet        # fleet profile
    python scripts/prepare.py --output generated/review-001            # write the bundle

This never contacts a cluster. All inputs must be valid before anything is written, and
an existing output directory is never touched.
"""
import argparse
import hashlib
import json
from pathlib import Path

import compat
import render
from render_cluster import hosts, racks, role_of
from render_common import profile_of

ROOT = Path(__file__).resolve().parents[1]


def load_inputs(config_dir):
    """Read the three input files. A profile may share the default model inventory."""
    def read(path):
        return json.loads(path.read_text(encoding='utf-8-sig'))

    inventory = config_dir / 'model-files.json'
    if not inventory.exists():
        inventory = ROOT / 'config' / 'model-files.json'
    return {'site': read(config_dir / 'site.json'),
            'elemental': read(config_dir / 'elemental.json'),
            'model-files': read(inventory)}


def unresolved(value, path):
    """List empty inputs by field name only; values may describe private infrastructure."""
    if value is None or value in ('', {}, []):
        return ['Resolve ' + path]
    if isinstance(value, dict):
        children = [(child, f'{path}.{key}') for key, child in value.items()]
    elif isinstance(value, list):
        children = [(child, f'{path}[{index}]') for index, child in enumerate(value)]
    else:
        return []
    return [problem for child, child_path in children for problem in unresolved(child, child_path)]


def placeable(gpus_by_rack):
    """Most replicas that fit while racks differ by at most one (the scheduler's rule).

    The smallest rack sets the pace: every other rack may hold only one replica more.
    """
    racks_left = [gpus for gpus in gpus_by_rack.values() if gpus]
    return sum(min(gpus, min(racks_left) + 1) for gpus in racks_left) if racks_left else 0


def check_capacity(site, elemental):
    """Every replica must still fit while hosts are down for an upgrade or a failure.

    Rancher upgrades hosts in name order, so they usually come from the same rack.
    A replica that cannot be placed uses up the disruption budget and stalls the upgrade.
    """
    down = elemental['gpu_upgrade_concurrency']
    gpu_pools = [pool for pool in elemental['pools'] if role_of(pool) == 'gpu']
    gpus = {}
    for pool in gpu_pools:
        gpus[pool['rack']] = gpus.get(pool['rack'], 0) + pool['quantity'] * pool['gpus_per_host']
    worst = min(placeable({**gpus, pool['rack']: gpus[pool['rack']]
                           - min(down, pool['quantity']) * pool['gpus_per_host']})
                for pool in gpu_pools)
    problems = []
    if site['replicas'] > worst:
        problems.append(f'site.replicas is {site["replicas"]}, but only {worst} can be placed evenly '
                        f'across racks with {down} GPU host(s) down ({hosts(elemental["pools"], "gpu")} '
                        f'hosts, {sum(gpus.values())} GPUs)')
    if site['minimum_racks'] > len(racks(elemental['pools'], 'gpu')):
        problems.append('site.minimum_racks is greater than the number of racks with GPU hosts')
    return problems


def check_inputs(data):
    """Return every problem found, so an operator can fix them in one pass."""
    problems = [problem for file, value in data.items() for problem in unresolved(value, file)]
    if problems:
        return problems
    site, elemental = data['site'], data['elemental']
    try:
        if profile_of(site) != profile_of(elemental):
            return ['site.profile and elemental.profile must match']
        render.elemental(elemental)
        render.workload(site, data['model-files'])
        if site['pod_security_version'] != 'v' + compat.line_of(elemental['rke2_version']):
            problems.append('site.pod_security_version must match elemental.rke2_version minor')
        if site['sglang_version'] != compat.load(compat.CANDIDATES)['sglang']:
            problems.append('site.sglang_version differs from versions/candidates.json')
        problems += compat.check_kit(elemental['rke2_version'])
        if profile_of(site) == 'fleet':
            problems += check_capacity(site, elemental)
    except (KeyError, ValueError, TypeError, AttributeError, OSError) as error:
        problems.append(f'Configuration invalid: {error}')
    return problems


def prepare(config_dir, output=None):
    data = load_inputs(config_dir)
    problems = check_inputs(data)
    if problems:
        raise ValueError('\n'.join(problems))
    if output is None:
        return
    # Build both manifests before creating the directory, so a failure leaves nothing behind.
    manifests = {'elemental.json': render.elemental(data['elemental']),
                 'workload.json': render.workload(data['site'], data['model-files'])}
    output.mkdir(parents=True, exist_ok=False)
    checksums = []
    for filename, items in manifests.items():
        content = (json.dumps({'apiVersion': 'v1', 'kind': 'List', 'items': items}, indent=2)
                   + '\n').encode()
        (output / filename).write_bytes(content)
        checksums.append(f'{hashlib.sha256(content).hexdigest()}  {filename}\n')
    (output / 'CHECKSUMS.txt').write_text(''.join(checksums), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--config-dir', type=Path, default=ROOT / 'config')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true', help='Report problems; write nothing')
    mode.add_argument('--output', type=Path, help='New directory for the review bundle')
    args = parser.parse_args()
    try:
        prepare(args.config_dir, args.output)
    except (ValueError, KeyError, TypeError, OSError) as error:
        parser.exit(2, f'Preparation blocked:\n{error}\n')
    print('Inputs valid; no cluster contacted.' if args.check
          else 'Review bundle created; follow Day 0 and Day 1 before deployment.')


if __name__ == '__main__':
    main()
