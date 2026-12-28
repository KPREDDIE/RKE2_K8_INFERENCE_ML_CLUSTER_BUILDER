# Running a fleet in Equinix colocation

For the person planning the cage: racks, power, network, and who does what.

**This means IBX colocation: your servers in Equinix's building.** Equinix Metal, the rented
bare-metal service, [closed on 30 June 2026](https://docs.equinix.com/metal/), so old guides
that provision servers through the Metal API no longer apply.

## Who is responsible for what

| Area | Equinix | You |
|---|---|---|
| Building, guards, visitor access | Yes | Keep the access list current; review it |
| Utility power, UPS, generators, cooling plant | Yes | Order enough; monitor your own racks |
| Cage, cabinets, cross-connects | Provides | Specify, label, audit |
| Servers, GPUs, switches, firewalls, disks | No | Everything, including firmware and disposal |
| Operating system, Kubernetes, model, data | No | Everything |
| Hands-on work | Smart Hands, on your ticket | Write exact instructions; verify the result |

Smart Hands staff should never receive passwords, registration media links or disk-erase
decisions. Identify hosts by rack position **and** serial number in every ticket.

## Rack layout

Kubernetes needs to know which rack a host is in, so losing one rack is survivable.

```text
Rack r1            Rack r2            Rack r3
server-r1          server-r2          server-r3        control plane, one per rack
system-r1          system-r2                           Argo CD, Prometheus
gpu-r1 x N         gpu-r2 x N         gpu-r3 x N       equal numbers per rack
switch A + B       switch A + B       switch A + B
```

`prepare.py` enforces the parts that software can check:

- 3 or 5 control-plane hosts, and no rack holding a majority of them.
- GPU and system hosts in at least two racks.
- Room for every replica with `gpu_upgrade_concurrency` GPU hosts down (one by default), while racks stay balanced to within one
  replica. The smallest rack therefore limits the total: keep racks equal.

It does **not** guarantee enough GPUs for a whole rack loss. If you need that, set `replicas`
no higher than the GPUs left after removing a rack (64 in the template).

Racks protect you only if they fail separately. Ask Equinix which cabinets share a power
distribution path, and do not put two "racks" on the same one. A single IBX is still one
building: surviving its loss needs a second cluster elsewhere, which this kit does not build.

## Power and cooling

GPU racks usually hit a power or cooling limit before they run out of space.

1. Take the **maximum** power draw from the server vendor's sizing tool, not the GPU's figure.
2. Give each server two feeds, A and B. Size each feed to carry the **whole** rack alone.
3. Get the contracted kW per cabinet, and the cooling method, in writing for your exact IBX.
4. Before going live, switch off feed A, then B, one rack at a time, under a change ticket.
   Nothing should restart. Keep the result as evidence.

Alert on GPU temperature ([alerts.yaml](../observability/alerts.yaml)) and on PDU load, which
comes from your PDUs rather than Kubernetes.

## Network

| Network | Carries | Who may reach it |
|---|---|---|
| Out-of-band | Server BMCs, switch consoles, PDUs | Operators only, through a VPN with MFA |
| Provisioning | Boot media, host registration | Closed except during enrolment |
| Cluster | Kubernetes and pod traffic between hosts | Cluster hosts only |
| Storage | Model volume, etcd backups | Hosts that need it |
| Client | Gateway to your applications | Your applications |

Open these ports **between cluster hosts only**
([RKE2 requirements](https://docs.rke2.io/install/requirements)):

| Port | To | Purpose |
|---|---|---|
| 6443/tcp, 9345/tcp | Control plane | Kubernetes API, host registration |
| 2379-2381/tcp | Control plane, from control plane only | etcd |
| 10250/tcp | All hosts | kubelet |
| 9099/tcp | All hosts | Canal health |
| 51820/udp | All hosts | Encrypted pod traffic (WireGuard, fleet profile) |

Also allow hosts to reach the Rancher server (443/tcp), your registry, DNS, NTP and the
backup store. Use two switches per rack and two cross-connects on separate paths.

WireGuard adds 60 bytes to each packet; make sure the switch MTU allows for it. WireGuard is
not FIPS-validated. If policy requires FIPS cryptography, record an exception or change the
network design before go-live.

`api_endpoint` in `config/fleet/elemental.json` is a DNS name you create. Point it at the
control-plane hosts, ideally through a TCP load balancer that health-checks port 6443.

## Growing the fleet

One cluster holds up to 250 hosts here, because the default address plan gives each host its
own /24 out of 10.42.0.0/16. Past that, build a second cluster: it also limits how much one
mistake can break.

To add GPU hosts:

1. Rack, cable and burn in the servers. Record serials in
   [site-inventory.csv](../architecture/site-inventory.csv).
2. Raise `quantity` in that rack's pool, or add a pool for new hardware. Keep racks even.
3. Run `prepare.py --check`, render, review the difference, apply.
4. Boot the new hosts, in batches of 50 or fewer. Wait for Ready and check GPU counts.
5. Raise `replicas` in `site.json` as a **separate** change, then run the smoke test.

Hosts in one pool share boot media, so they must have identical disks. The kit selects the
disk by name **and** size range and asks for evidence, because a wrong match erases data.
Different hardware goes in its own pool.

## Model storage at fleet size

Every replica mounts the same volume read-only, so it must allow many hosts
(`ReadOnlyMany`). Each replica reads and hashes the whole model (about 54 GB) at startup, so
starting 64 at once moves about 3.5 TB. Measure this before you need it in a recovery. The
rolling update replaces one replica at a time.

## Before go-live

- [ ] Equinix SOC 2 Type II report obtained **for your IBX**, reviewed, and its customer
      responsibilities assigned to named people. IBX pages list their certifications
      ([example](https://www.equinix.com/locations/americas-colocation/united-states-colocation/silicon-valley-data-centers/sv2/)).
- [ ] Power feed test, switch failover test and control-plane host loss test recorded.
- [ ] Rack labels in Kubernetes match the physical racks (walk the cage and check).
- [ ] etcd restore rehearsed from the off-site copy.
- [ ] BMC default passwords changed; BMC network unreachable from the cluster network.
- [ ] Failed-disk process agreed: disks stay in the cage or are destroyed with a certificate.
