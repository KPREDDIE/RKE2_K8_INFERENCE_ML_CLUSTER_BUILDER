"""Small validation helpers shared by the renderers. Every check fails closed."""
import re

DIGEST = re.compile(r'[^\s@]+@sha256:[0-9a-f]{64}')
DNS_LABEL = re.compile(r'[a-z0-9](?:[-a-z0-9]*[a-z0-9])?')

# Node labels written by the cluster renderer and read by the workload renderer.
POOL_LABEL = 'acmecorp.io/pool'
RACK_LABEL = 'acmecorp.io/rack'
REGION_LABEL = 'topology.kubernetes.io/region'
ZONE_LABEL = 'topology.kubernetes.io/zone'

PROFILES = ('demo', 'fleet')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def is_count(value, low, high):
    """True for a real integer in range. bool is an int in Python, so exclude it."""
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def name(value):
    require(isinstance(value, str) and len(value) <= 63 and DNS_LABEL.fullmatch(value),
            f'Invalid Kubernetes name: {value!r}')
    return value


def immutable(value):
    """Accept only repo@sha256:<digest>; tags can change after review."""
    require(isinstance(value, str) and DIGEST.fullmatch(value),
            'Immutable image repo@sha256 digest required')
    require(len(set(value.rsplit(':', 1)[1])) > 1, 'Obvious placeholder digest refused')
    return value


def profile_of(config):
    profile = config.get('profile', 'demo')
    require(profile in PROFILES, 'profile must be demo or fleet')
    return profile


def reject_unknown(config, allowed, where):
    """A misspelled safety setting must be an error, not silently ignored."""
    unknown = sorted(set(config) - set(allowed))
    require(not unknown, f'Unknown setting in {where}: {", ".join(unknown)}')


def obj(kind, object_name, namespace=None, spec=None, api='v1', labels=None, **extra):
    """Build one Kubernetes object."""
    item = {'apiVersion': api, 'kind': kind, 'metadata': {'name': object_name}}
    if namespace:
        item['metadata']['namespace'] = namespace
    if labels:
        item['metadata']['labels'] = labels
    if spec is not None:
        item['spec'] = spec
    item.update(extra)
    return item
