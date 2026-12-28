"""Check that a set of component versions is documented to work together.

Why this exists: "newest release of everything" is not a working combination. For
example, RKE2 1.37 is newer than Rancher 2.15 can manage. This check compares a version
tuple with rules copied from vendor sources (versions/compatibility.json) and fails
closed: a release line that is not in the rules is an error, not a guess.

A pass means the vendors document the combination. It does not certify your hardware.

    python scripts/compat.py                    # check versions/candidates.json
    python scripts/compat.py --rke2 v1.37.3+rke2r1   # try a different RKE2 version
"""
import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANDIDATES = ROOT / 'versions' / 'candidates.json'
RULES = ROOT / 'versions' / 'compatibility.json'


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def parse(version):
    """'v1.36.7+rke2r1' -> (1, 36, 7). Pre-releases are refused."""
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)(?:\+[0-9A-Za-z.]+)?', str(version))
    if not match:
        raise ValueError(f'Not a stable release version: {version}')
    return tuple(int(part) for part in match.groups())


def line_of(version):
    """'v2.15.5' -> '2.15'"""
    major, minor, _ = parse(version)
    return f'{major}.{minor}'


def minor_pair(text):
    major, minor = text.split('.')
    return int(major), int(minor)


def check(versions, rules):
    """Return a list of problems. An empty list means every rule passed."""
    problems = []
    kubernetes = line_of(versions['rke2'])

    for component, lines in rules['components'].items():
        version = versions.get(component)
        if version is None:
            problems.append(f'{component}: no version pinned')
            continue
        rule = lines.get(line_of(version))
        if rule is None:
            problems.append(f'{component} {version}: release line not in compatibility.json; '
                            'add it with a vendor source before using it')
            continue

        if 'kubernetes' in rule:
            low, high = rule['kubernetes']
            if not minor_pair(low) <= minor_pair(kubernetes) <= minor_pair(high):
                problems.append(f'{component} {version} supports Kubernetes {low} to {high}, '
                                f'but RKE2 is {versions["rke2"]} ({rule["source"]})')

        # Highest/lowest patch a component is known to accept, e.g. Rancher's RKE2 catalogue.
        newest = rule.get('newest_rke2', {}).get(kubernetes)
        if newest and parse(versions['rke2']) > parse(newest):
            problems.append(f'{component} {version} does not offer RKE2 {versions["rke2"]} yet; '
                            f'newest listed is {newest} ({rule["source"]})')
        if 'minimum' in rule and parse(version) < parse(rule['minimum']):
            problems.append(f'{component} {version} is below the minimum fixed release '
                            f'{rule["minimum"]} ({rule["source"]})')

        # Some components are released for one specific line of another component.
        for other, allowed in rule.get('requires', {}).items():
            if line_of(versions[other]) not in allowed:
                problems.append(f'{component} {version} needs {other} {" or ".join(allowed)}, '
                                f'but {other} is {versions[other]} ({rule["source"]})')
    return problems


def check_kit(rke2_version=None):
    """Check the kit's pins, optionally with the RKE2 version from a site configuration."""
    versions = load(CANDIDATES)
    if rke2_version:
        versions['rke2'] = rke2_version
    return check(versions, load(RULES))


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--rke2', help='Check this RKE2 version instead of the pinned one')
    args = parser.parse_args()
    try:
        problems = check_kit(args.rke2)
    except (ValueError, KeyError, OSError) as error:
        parser.exit(2, f'Compatibility check could not run: {error}\n')
    if problems:
        parser.exit(1, 'Versions do not work together:\n- ' + '\n- '.join(problems) + '\n')
    print('Versions are a documented combination; hardware still needs site evidence')


if __name__ == '__main__':
    main()
