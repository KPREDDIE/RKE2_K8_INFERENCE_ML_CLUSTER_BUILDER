"""Render the Elemental and Rancher objects that enrol hosts and build the RKE2 cluster.

WARNING: rendering is harmless, but applying these objects and booting the generated
media ERASES the selected install disk on every host that boots it.

demo   one control-plane host and one GPU host.
fleet  3 or 5 control-plane hosts in separate racks, CPU "system" hosts for platform
       services, and any number of GPU hosts. Adds CIS hardening, API auditing, encrypted
       pod traffic and off-site etcd snapshots.
"""
import re
from pathlib import Path

from render_common import (POOL_LABEL, RACK_LABEL, REGION_LABEL, ZONE_LABEL, immutable,
                           is_count, name, obj, profile_of, reject_unknown, require)

ROOT = Path(__file__).resolve().parents[1]
ELEMENTAL_API = 'elemental.cattle.io/v1beta1'
ROLES = ('server', 'system', 'gpu')
CLUSTER_POD_LIMIT_HOSTS = 250   # default 10.42.0.0/16 gives each host a /24: 256 hosts at most

COMMON_SETTINGS = {
    'profile', 'cluster_name', 'management_namespace', 'rke2_version', 'seed_image',
    'compatibility_evidence', 'ssh_public_key', 'pools',
}
FLEET_SETTINGS = {
    'location', 'api_endpoint', 'cis_host_image_evidence', 'audit_log', 'etcd_backup',
    'gpu_upgrade_concurrency',
}
POOL_SETTINGS = {'name', 'role', 'quantity', 'install_device', 'install_device_selector',
                 'rack', 'gpus_per_host', 'identical_hardware_evidence'}
SIZE = re.compile(r'([1-9]\d*)(Gi|Ti)')
WHOLE_DISK = re.compile(r'/dev/(?:nvme\d+n\d+|[sv]d[a-z]+)')
BY_ID = re.compile(r'/dev/disk/by-id/[A-Za-z0-9][A-Za-z0-9._:+-]*')
CRON = re.compile(r'(?:[\d*/,-]+ ){4}[\d*/,-]+')


def gibibytes(size):
    number, unit = SIZE.fullmatch(size).groups()
    return int(number) * (1024 if unit == 'Ti' else 1)


# --- input checks ---------------------------------------------------------------------

def role_of(pool):
    """Demo pools are named after their role, so 'role' is optional there."""
    return pool.get('role', pool['name'])


def install_target(pool):
    """Choose the disk to erase. Ambiguity is refused because a wrong guess loses data.

    One host: name the exact disk by its persistent id.
    Several identical hosts: serial numbers differ, so match one device name AND a narrow size.
    """
    device, selector = pool.get('install_device'), pool.get('install_device_selector')
    label = pool['name']
    if pool['quantity'] == 1 and not selector:
        require(isinstance(device, str) and BY_ID.fullmatch(device)
                and not re.search(r'-part\d+$', device),
                f'Pool {label}: verified persistent install disk by-id is required')
        return {'device': device}

    require(not device, f'Pool {label}: set install_device or install_device_selector, not both')
    require(isinstance(selector, dict)
            and set(selector) == {'name', 'larger_than', 'smaller_than'},
            f'Pool {label}: hosts sharing a registration need install_device_selector '
            'with name, larger_than and smaller_than')
    require(isinstance(selector['name'], str) and WHOLE_DISK.fullmatch(selector['name']),
            f'Pool {label}: selector name must be one whole disk such as /dev/nvme0n1')
    require(all(isinstance(selector[k], str) and SIZE.fullmatch(selector[k])
                for k in ('larger_than', 'smaller_than')),
            f'Pool {label}: selector sizes must look like 400Gi')
    low, high = gibibytes(selector['larger_than']), gibibytes(selector['smaller_than'])
    require(low < high <= 4 * low,
            f'Pool {label}: size range must be narrow (at most 4x), or it could match a data disk')
    require(pool.get('identical_hardware_evidence'),
            f'Pool {label}: evidence that every host has the same disk layout is required')
    return {'device-selector': [
        {'key': 'Name', 'operator': 'In', 'values': [selector['name']]},
        {'key': 'Size', 'operator': 'Gt', 'values': [selector['larger_than']]},
        {'key': 'Size', 'operator': 'Lt', 'values': [selector['smaller_than']]},
    ]}


def check_pools(pools):
    require(isinstance(pools, list) and pools, 'At least one pool required')
    names = [name(pool['name']) for pool in pools]
    require(len(set(names)) == len(names), 'Pool names must be unique')
    disks = [pool['install_device'] for pool in pools if pool.get('install_device')]
    require(len(set(disks)) == len(disks), 'Two pools name the same physical install disk')
    for pool in pools:
        reject_unknown(pool, POOL_SETTINGS, f'pool {pool["name"]}')
        require(role_of(pool) in ROLES, f'Pool {pool["name"]}: role must be server, system or gpu')
        require(is_count(pool['quantity'], 1, CLUSTER_POD_LIMIT_HOSTS),
                f'Pool {pool["name"]}: quantity must be a positive whole number')


def check_demo(config):
    pools = config['pools']
    require({role_of(p) for p in pools} == {'server', 'gpu'} and len(pools) == 2,
            'Demo needs exactly one server pool and one gpu pool')
    require(all(p['quantity'] == 1 for p in pools),
            'Demo is one host per pool; use the fleet profile for more')


def hosts(pools, role):
    return sum(p['quantity'] for p in pools if role_of(p) == role)


def racks(pools, role):
    return {p['rack'] for p in pools if role_of(p) == role}


def check_fleet(config):
    pools = config['pools']
    for pool in pools:
        name(pool.get('rack'))
        if role_of(pool) == 'gpu':
            require(is_count(pool.get('gpus_per_host'), 1, 16),
                    f'Pool {pool["name"]}: gpus_per_host is required')

    # etcd keeps working only while a majority of servers is up, so losing any single
    # rack must never remove a majority. An even count adds risk without adding tolerance.
    servers = hosts(pools, 'server')
    require(servers in (3, 5), 'Fleet needs 3 or 5 server hosts in total')
    for rack in racks(pools, 'server'):
        in_rack = sum(p['quantity'] for p in pools if role_of(p) == 'server' and p['rack'] == rack)
        require(in_rack <= servers // 2, f'Rack {rack} holds a majority of servers; spread them out')
    for role in ('system', 'gpu'):
        require(len(racks(pools, role)) >= 2, f'Fleet needs {role} hosts in at least 2 racks')
    require(sum(p['quantity'] for p in pools) <= CLUSTER_POD_LIMIT_HOSTS,
            f'More than {CLUSTER_POD_LIMIT_HOSTS} hosts needs a larger cluster-cidr; '
            'record an ADR and extend this renderer, or build a second cluster')

    location = config['location']
    reject_unknown(location, {'region', 'zone'}, 'location')
    for key in ('region', 'zone'):
        name(location[key])
    endpoint = config['api_endpoint']
    require(isinstance(endpoint, str) and '.' in endpoint
            and all(name(part) for part in endpoint.split('.')),
            'api_endpoint must be a DNS name, without scheme or port')
    require(config.get('cis_host_image_evidence'),
            'Evidence that the host image has the etcd user and CIS sysctls is required')

    audit = config['audit_log']
    reject_unknown(audit, {'max_age_days', 'max_backups', 'max_size_mb'}, 'audit_log')
    require(is_count(audit['max_age_days'], 30, 3650) and is_count(audit['max_backups'], 10, 1000)
            and is_count(audit['max_size_mb'], 100, 10000),
            'audit_log is below the CIS minimum (30 days, 10 files, 100 MB)')

    backup = config['etcd_backup']
    reject_unknown(backup, {'endpoint', 'endpoint_ca', 'bucket', 'folder', 'region',
                            'credential_name', 'schedule', 'retention'}, 'etcd_backup')
    for key in ('endpoint', 'bucket', 'folder', 'region', 'credential_name'):
        require(isinstance(backup[key], str) and backup[key], f'etcd_backup.{key} required')
    require('://' not in backup['endpoint'], 'etcd_backup.endpoint is a host name, without scheme')
    # Rancher looks the credential up in its global namespace and ignores any other.
    require(re.fullmatch(r'(?:cattle-global-data:)?[a-z0-9][-a-z0-9.]*', backup['credential_name']),
            'etcd_backup.credential_name is a name, or cattle-global-data:name')
    require(isinstance(backup['schedule'], str) and CRON.fullmatch(backup['schedule']),
            'etcd_backup.schedule must be a five-field cron expression')
    authority = backup.get('endpoint_ca')
    require(authority is None or str(authority).startswith('-----BEGIN CERTIFICATE-----'),
            'etcd_backup.endpoint_ca must be the PEM certificate text, not a file path')
    require(is_count(backup['retention'], 5, 1000), 'Keep at least 5 etcd snapshots')
    # A plain count, because prepare.py must know how many GPU hosts can be down at once.
    require(is_count(config['gpu_upgrade_concurrency'], 1, 10),
            'gpu_upgrade_concurrency must be a whole number from 1 to 10')


def check_cluster(config):
    profile = profile_of(config)
    reject_unknown(config, COMMON_SETTINGS | (FLEET_SETTINGS if profile == 'fleet' else set()),
                   'elemental.json')
    name(config['cluster_name'])
    name(config['management_namespace'])
    immutable(config['seed_image'])
    require(config.get('compatibility_evidence'), 'Rancher/Elemental/RKE2/OS support evidence required')
    require(re.fullmatch(r'v\d+\.\d+\.\d+\+rke2r\d+', config['rke2_version']),
            'Stable RKE2 version required')
    key = config.get('ssh_public_key')
    require(isinstance(key, str) and key.startswith(('ssh-ed25519 ', 'ssh-rsa ', 'ecdsa-sha2-')),
            'Operator SSH public key required; never provide a private key')
    check_pools(config['pools'])
    (check_fleet if profile == 'fleet' else check_demo)(config)


# --- objects --------------------------------------------------------------------------

def host_objects(config, pool):
    """Registration, boot media and selector for one pool."""
    cluster, ns = config['cluster_name'], config['management_namespace']
    registration = name(f'{cluster}-{pool["name"]}')
    # Cluster + pool labels stop a host from joining the wrong cluster or role.
    labels = {'acmecorp-cluster': cluster, 'acmecorp-role': role_of(pool),
              'acmecorp-pool': pool['name']}
    spec = {
        'machineInventoryLabels': labels,
        'config': {
            'cloud-config': {'users': [{'name': 'root',
                                        'ssh_authorized_keys': [config['ssh_public_key']]}]},
            'elemental': {'install': {**install_target(pool), 'reboot': True, 'debug': False}},
        },
    }
    if profile_of(config) == 'fleet':
        # Unique, traceable host names: the serial number printed on the chassis.
        spec['machineName'] = f'{registration}-${{Product/SerialNumber}}'
    return [
        obj('MachineRegistration', registration, ns, spec, api=ELEMENTAL_API),
        obj('SeedImage', registration, ns, {
            'baseImage': config['seed_image'], 'type': 'iso', 'targetPlatform': 'linux/x86_64',
            'cleanupAfterMinutes': 60,
            'registrationRef': {'apiVersion': ELEMENTAL_API, 'kind': 'MachineRegistration',
                                'name': registration, 'namespace': ns}}, api=ELEMENTAL_API),
        obj('MachineInventorySelectorTemplate', registration, ns, {
            'template': {'spec': {'selector': {'matchLabels': labels}}}}, api=ELEMENTAL_API),
    ]


def machine_pool(config, pool):
    role = role_of(pool)
    result = {
        'name': pool['name'],
        'quantity': pool['quantity'],
        'controlPlaneRole': role == 'server',
        'etcdRole': role == 'server',
        'workerRole': role != 'server',
        'machineConfigRef': {'apiVersion': ELEMENTAL_API, 'kind': 'MachineInventorySelectorTemplate',
                             'name': f'{config["cluster_name"]}-{pool["name"]}'},
        # Never delete and reinstall a physical host automatically because it went quiet.
        'unhealthyNodeTimeout': '0s',
        'labels': {POOL_LABEL: role},
    }
    if profile_of(config) == 'fleet':
        result['drainBeforeDelete'] = True
        result['labels'].update({RACK_LABEL: pool['rack'],
                                 REGION_LABEL: config['location']['region'],
                                 ZONE_LABEL: config['location']['zone']})
        if role == 'gpu':
            # Keep ordinary pods off expensive GPU hosts.
            result['taints'] = [{'key': 'nvidia.com/gpu', 'value': 'present', 'effect': 'NoSchedule'}]
    return result


def cluster_object(config):
    fleet = profile_of(config) == 'fleet'
    settings = {
        'cni': 'canal',
        # No ingress controller: nothing in this kit is published outside the cluster.
        'ingress-controller': ['none'],
        'write-kubeconfig-mode': '0600',
    }
    rke = {
        'machinePools': [machine_pool(config, pool) for pool in config['pools']],
        'machineGlobalConfig': settings,
        'etcd': {'snapshotScheduleCron': '0 */6 * * *', 'snapshotRetention': 5},
    }
    spec = {'kubernetesVersion': config['rke2_version'], 'rkeConfig': rke}
    if fleet:
        add_fleet_settings(config, spec)
    return obj('Cluster', config['cluster_name'], config['management_namespace'], spec,
               api='provisioning.cattle.io/v1')


def add_fleet_settings(config, spec):
    rke, audit, backup = spec['rkeConfig'], config['audit_log'], config['etcd_backup']
    rke['machineGlobalConfig'].update({
        'profile': 'cis',
        'tls-san': [config['api_endpoint']],
        # Rancher writes this text to each control-plane host and passes RKE2 the path.
        'audit-policy-file': (ROOT / 'platform' / 'audit-policy.yaml').read_text(encoding='utf-8'),
        'kube-apiserver-arg': [
            f'audit-log-maxage={audit["max_age_days"]}',
            f'audit-log-maxbackup={audit["max_backups"]}',
            f'audit-log-maxsize={audit["max_size_mb"]}',
            'audit-log-path=/var/lib/rancher/rke2/server/logs/audit.log'],
    })
    # Encrypt pod traffic between racks (WireGuard; not a FIPS-validated algorithm).
    rke['chartValues'] = {'rke2-canal': {'flannel': {'backend': 'wireguard'}}}

    s3 = {'endpoint': backup['endpoint'], 'bucket': backup['bucket'], 'folder': backup['folder'],
          'region': backup['region'], 'cloudCredentialName': backup['credential_name'],
          'skipSSLVerify': False}
    if backup.get('endpoint_ca'):
        s3['endpointCA'] = backup['endpoint_ca']
    rke['etcd'] = {'snapshotScheduleCron': backup['schedule'],
                   'snapshotRetention': backup['retention'], 's3': s3}

    drain = {'enabled': True, 'ignoreDaemonSets': True, 'deleteEmptyDirData': True,
             'force': False, 'disableEviction': False, 'timeout': 1800, 'gracePeriod': -1}
    # Replicas leave a GPU host one at a time, each waiting up to 45 minutes for its
    # replacement to load, so a dense host needs far longer than the usual drain timeout.
    densest = max(pool['gpus_per_host'] for pool in config['pools'] if role_of(pool) == 'gpu')
    worker_drain = dict(drain, timeout=densest * 2700)
    rke['upgradeStrategy'] = {
        'controlPlaneConcurrency': '1', 'controlPlaneDrainOptions': dict(drain),
        'workerConcurrency': str(config['gpu_upgrade_concurrency']),
        'workerDrainOptions': worker_drain}
    # 'profile: cis' alone also blocks Rancher's own agents, and the cluster would never
    # become Ready. This built-in template is equally strict but exempts Rancher namespaces.
    spec['defaultPodSecurityAdmissionConfigurationTemplateName'] = 'rancher-restricted'
    # Direct API access keeps working if the Rancher management plane is down.
    spec['localClusterAuthEndpoint'] = {'enabled': True, 'fqdn': config['api_endpoint']}


def elemental(config):
    """Return every management-cluster object, or raise ValueError before building any."""
    check_cluster(config)
    items = []
    for pool in config['pools']:
        items.extend(host_objects(config, pool))
    items.append(cluster_object(config))
    return items
