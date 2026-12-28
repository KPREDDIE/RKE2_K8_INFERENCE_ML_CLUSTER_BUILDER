# Operator quick start

Goal: turn site information into files that colleagues can review. Nothing in this guide
changes a server. Commands work in bash and PowerShell.

## 1. Choose a profile

| | `demo` | `fleet` |
|---|---|---|
| Config folder | `config` | `config/fleet` |
| Hosts | 2 | 7 or more |
| Survives a host failure | No | Yes |
| API key required | No | Yes |
| CIS hardening, audit log, off-site backup | No | Yes |

## 2. See what is missing

```bash
python scripts/prepare.py --check --config-dir config
```

It fails at first and lists the empty fields. Fill them in using approved sources.

### Fields in both profiles

| File | Field | What to enter |
|---|---|---|
| `elemental.json` | `seed_image` | OS installer image from your registry, as `repo@sha256:...` |
| | `ssh_public_key` | Operator **public** key |
| | `install_device` | Disk to **erase**, as `/dev/disk/by-id/...`, confirmed on that host |
| | `compatibility_evidence` | Ticket or document proving your OS, driver and hardware combination |
| `site.json` | `runtime_image` | SGLang image, as `repo@sha256:...` |
| | `gpu_node` | GPU host name (demo only) |
| | `model_pvc` | Existing volume that holds the model |
| | `compatibility_evidence` | Proof that this SGLang image works with your GPU and driver |
| `model-files.json` | `files` | Every model file with its approved SHA-256 |

### Extra fields for a fleet

| File | Field | What to enter |
|---|---|---|
| `elemental.json` | `location` | `region` (metro) and `zone` (building), lower case, such as `tr` and `tr2` |
| | `api_endpoint` | DNS name for the Kubernetes API |
| | `cis_host_image_evidence` | Proof that the OS image has the `etcd` user and CIS kernel settings ([Day 0](day0-elemental.md#cis-host-image)) |
| | `etcd_backup` | S3-compatible storage in another building, and the Rancher credential name. Add `endpoint_ca` (PEM text) for a private CA |
| | `pools` | One entry per rack and role; see the [Equinix guide](equinix-colo.md#rack-layout) |
| | `install_device_selector` | For pools of identical hosts: one disk name **and** a narrow size range |
| | `identical_hardware_evidence` | Proof that every host in the pool has that disk layout |
| `site.json` | `replicas`, `minimum_racks` | Number of model copies and how many racks they must span |
| | `capacity_evidence` | Load-test result that justifies the limits |
| | `api_key_secret` | Name of the Secret you will create on [Day 1](day1-deploy-test.md#create-the-api-keys) |
| | `client_namespace` | Namespace of your API gateway |

Never put passwords, private keys, API keys or registration links in these files.

## 3. Write the review bundle

```bash
python scripts/prepare.py --config-dir config --output generated/review-001
```

You get `elemental.json`, `workload.json` and `CHECKSUMS.txt`. Attach them to the change
request. Reviewers should confirm the disks, host counts, image digests and rack names.

## 4. Continue to Day 0

[Day 0](day0-elemental.md) installs the servers. [Day 1](day1-deploy-test.md) deploys the model.

## When something fails

| Message | What to do |
|---|---|
| `Resolve site.runtime_image` | That field is empty. Fill it in. |
| `supports Kubernetes 1.34 to 1.36, but RKE2 is ...` | The versions do not work together. See [versions](../architecture/releases.md). |
| `release line not in compatibility.json` | Add a rule with a vendor source, or use a listed version. |
| `Unknown setting in ...` | Check the spelling. |
| `only N can be placed evenly across racks ...` | Lower `replicas` or add GPU hosts. |
| `Rack ... holds a majority of servers` | Spread control-plane hosts over more racks. |
| `File exists` | Choose a new output folder. Old reviews are kept. |
| Python opens the Windows Store | Use the full path to your Python installation. |
