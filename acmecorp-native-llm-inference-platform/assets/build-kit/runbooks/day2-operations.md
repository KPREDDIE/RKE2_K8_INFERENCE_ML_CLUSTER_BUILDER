# Day 2: operate, upgrade and recover

Before touching anything, note the release ID, cluster context, symptom, time and ticket
number. Never paste tokens, prompts, answers or registration links into a ticket.

## Symptom table

| Symptom | Check first | Then |
|---|---|---|
| No replica serving | Recent change? Then GPU hosts, model volume, API key Secret | [Roll back](#roll-back) if a change came first; otherwise find the matching row below |
| GPU too hot | Other GPUs in the rack, PDU load, cage temperature | Open an Equinix ticket; drain the host if it stays hot |
| Model pod is Pending | `kubectl describe pod`: volume bound? GPU free? enough healthy racks? | Fix capacity or the volume. A replica also stays Pending if placing it would unbalance the racks. |
| `verify-model` fails | Model files, permissions, approved checksums | Restore the approved copy. **Never bypass the check.** Escalate to Security if a file changed unexpectedly. |
| GPU missing or XID error | GPU Operator pods, `nvidia-smi`, host kernel log | [Replace a failed GPU host](#replace-a-failed-gpu-host) |
| Slow answers, queue growing | `sglang:num_queue_reqs`, GPU memory, request sizes | Add replicas or limit traffic at the gateway. Do not add retries. |
| Clients get 401 | Key in the gateway matches the Secret; pods restarted after rotation | [Rotate the API keys](#rotate-the-api-keys) |
| Wrong or empty answers | Model revision, reasoning setting, token limit | [Roll back](#roll-back). Do not weaken the test. |
| No metrics | Client label `acmecorp.metrics-client=true`, port 30001, DNS name `sglang-metrics` | Fix monitoring. Serving is unaffected. |
| Host will not register | Management context, TPM, labels, clock, CA trust | Fix the configuration. Do not install by hand. |
| Rancher is down | Is the model still serving? | Serving continues. Freeze changes and restore Rancher. |

## Routine work

| When | Do |
|---|---|
| Daily | Look at firing alerts and hosts that are not Ready |
| Weekly | Read SUSE, NVIDIA and SGLang security notices; confirm an etcd snapshot reached off-site storage |
| Monthly | Patch; check certificate expiry; compare running images with the approved list |
| Quarterly | Review access rights, including the cage list; rehearse an etcd restore |
| Yearly | Review the Equinix SOC report; rotate the root SSH key |

## Upgrade

Change **one layer at a time** and keep the previous files until the new release is accepted.

1. Update versions as described in [versions](../architecture/releases.md#how-to-update-a-version).
2. Confirm a fresh etcd snapshot exists off-site.
3. Try it on a test cluster. Run the smoke test there.
4. Render, review the difference, get approval, apply.
5. Watch the rollout and run the smoke test again. Save the evidence file.

In a fleet, hosts are drained and upgraded one control-plane host at a time and
`gpu_upgrade_concurrency` workers at a time (1 by default; higher needs more spare GPUs). The disruption budget lets only one model
replica be evicted at once, so expect draining to be slow: a replica may take 30 minutes to
reload, and a host with eight replicas can take several hours. The drain timeout is set for
that. Measure the real reload time before scheduling the change window. In the demo, every upgrade is an outage.

## Roll back

- **Model or SGLang:** revert the Git commit, let Argo CD sync, run the smoke test.
- **Host image or driver:** reinstall from the previous approved image, one host at a time.
- **Kubernetes:** do not downgrade in place. Restore the pre-upgrade etcd snapshot using the
  [RKE2 procedure](https://docs.rke2.io/datastore/backup_restore), or rebuild.

## Replace a failed GPU host

1. Stop new work landing on it: `kubectl cordon HOST`.
2. Move its replicas: `kubectl drain HOST --ignore-daemonsets --delete-emptydir-data`.
   The remaining hosts have room, because `prepare.py` reserves room for one host, counting rack balance.
3. Open a ticket with the rack position **and** serial number. Keep the failed disk.
4. After repair, reinstall through Day 0, check the GPU count, then `kubectl uncordon HOST`.
5. If only one GPU failed, still take the whole host out: its neighbours share power and cooling.

## Losing a whole rack

The service moves to the other racks by itself if they have enough free GPUs; the rest stay
Pending. Kubernetes waits about 5 minutes before it moves pods off a dead host. Do not
power hosts back on one by one while the cause is unknown.

## Rotate the API keys

SGLang holds one API key at a time, so rotation causes brief 401 errors unless the gateway
can try both keys.

1. Create a new Secret with a new name, and set `api_key_secret` to it.
2. Teach the gateway the new key, keeping the old one as a fallback.
3. Render, review and deploy. Replicas restart one at a time.
4. When all are updated, remove the old key from the gateway and delete the old Secret.

## Recovery drill

A backup you have not restored is only a hope. In an **isolated** network:

1. Restore Rancher from its own backup. Never let two Rancher servers manage the same hosts.
2. Restore etcd from the **off-site** copy. You also need the original RKE2 server token;
   without it the snapshot cannot be decrypted. Store that token separately.
3. Rebuild one GPU host from the approved image.
4. Mount the model, let the verifier pass, run the smoke test.
5. Record how long it took and how much state was lost. Compare with your targets.

Rancher backups, etcd snapshots and model storage are three separate things. You need all three.
