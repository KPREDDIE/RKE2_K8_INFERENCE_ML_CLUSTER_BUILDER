# Control map for bank and SOC reviews

For auditors, risk teams, and engineers collecting evidence for them.

## Read this first

**Software cannot be "SOC 3 compliant", and this repository does not claim to be.** A SOC
report is an independent CPA's opinion on how an *organization* ran its controls over a
period. This kit gives you controls that are built in, and shows what evidence each produces.

| Term | What it means here |
|---|---|
| SOC 2 | Detailed report for customers under NDA. This is what a bank's vendor-risk team asks for. |
| SOC 3 | Short public summary on the same criteria. You normally get it alongside a SOC 2 Type II. |
| SOC 1 | About controls affecting customers' financial reporting. Usually not relevant to inference. |
| SSAE 18 | The attestation standard CPAs follow. SOC 2 and 3 use sections AT-C 105 and 205, since amended by later statements, including [SSAE 20 and 21](https://www.aicpa-cima.com/cpe-learning/publication/soc-2-reporting-on-an-examination-of-controls-at-a-service-organization-relevant-to-security-availability-processing-integrity-confidentiality-or-privacy-OPL). Ask your auditor which apply. |
| Trust Services Criteria | The checklist itself: the [2017 criteria with 2022 points of focus](https://www.aicpa-cima.com/resources/download/2017-trust-services-criteria-with-revised-points-of-focus-2022). |

Revised criteria were [proposed in November 2026](https://trustlists.org/compliance/soc-2/)
and would [renumber many IDs](https://cloudsecurityalliance.org/articles/soc-2-is-getting-an-update-what-the-revised-trust-services-criteria-mean-for-your-organization).
Confirm with your auditor which edition your report will use.

A bank running this only for itself may not need a SOC report at all; its internal audit may
use the same criteria. Your compliance team decides.

## What the kit provides

"Built in" means the fleet profile renders it. Some tests check only the generated file.
Cluster tests ran on a disposable cluster with a stub model server and simulated GPUs: that is
evidence of **design**, not evidence that your controls operated. "You" means nobody has done it
until you do. Criteria descriptions are paraphrased.

| Criterion | Subject | Built in | Evidence it produces | You |
|---|---|---|---|---|
| CC6.1 | Logical access | API and admin keys required; SGLang control paths blocked; no service-account token in pods; secrets encrypted in etcd | Smoke `access-control`; cluster test `rke2-secrets-encrypted` | Key rotation, SSO, MFA, RBAC design |
| CC6.2, 6.3 | Granting and removing access | Access-right changes audited in full | Audit log | Joiner/leaver process, quarterly access review |
| CC6.4 | Physical access | None | None | Equinix report plus your own cage access review |
| CC6.5 | Disposal | None | None | Disk destruction certificates |
| CC6.6 | Outside threats | No public Service or ingress; default-deny network policy; no pod egress | Smoke `services-private`, `network-policies`; cluster tests `node-stranger-blocked`, `fleet-gateway-api-port-only`, `node-no-egress` | Perimeter firewall, gateway, penetration test |
| CC6.7 | Data in transit | WireGuard between hosts; TLS required for remote smoke tests | Rendered Cluster object | TLS at the gateway; FIPS decision |
| CC6.8 | Unauthorized software | Images by digest only; model files checksum-verified; restricted pods | Cluster tests `node-tampered-model-blocked`, `api-rejects-privileged-pod` | Image signing, scanning, admission policy |
| CC7.1 | Finding weaknesses | CIS profile; version gate refuses a known-vulnerable SGLang | `compat.py` output | Vulnerability scanning, CIS benchmark scan |
| CC7.2 | Monitoring | API audit log; per-replica metrics; starter alert rules that you apply on Day 1 | Audit log; alert history | Send both to your SIEM and on-call tool |
| CC7.3-7.5 | Handling incidents | Symptom table and recovery steps in [Day 2](../runbooks/day2-operations.md) | None | Incident plan, contacts, exercises |
| CC8.1 | Change management | Generated files with checksums; tests on every pull request; refuses to overwrite review bundles | Pull request, CI run, `CHECKSUMS.txt`, smoke evidence JSON | Branch protection, required reviewer, change ticket |
| CC9.2 | Vendor risk | None | None | Equinix, SUSE and NVIDIA vendor reviews |
| A1.1 | Capacity | Refuses replica counts that cannot survive one GPU host loss; queue alert | `prepare.py` output | Load test, growth forecast |
| A1.2 | Environment and backup | etcd snapshots every 4 hours to off-site storage; rack-aware placement | Cluster test `fleet-rack-loss` | Power tests; immutable backup storage |
| A1.3 | Recovery testing | Procedure only | None | Rehearse the restore; record the time taken |
| C1.1, C1.2 | Confidential data | No prompt logging; label allowlist on metrics; keys never in manifests | `otel-collector.yaml`, `audit-policy.yaml` | Data classification, retention and deletion rules |

Processing Integrity and Privacy are not mapped: they depend on your application.

### Audit log retention

Each control-plane host keeps API audit logs for 30 days (10 files of 100 MB, whichever limit
is reached first). That is a local buffer, **not** a retention policy: a busy cluster can fill
it in less time. Ship logs to storage that administrators of this cluster cannot delete, and
keep them for the period your records policy requires.

## Equinix in your report

Equinix is a **subservice organization**. Most companies use the *carve-out* method: your
report leaves out Equinix's controls, says so, and relies on Equinix's own report. You must
then review that report every year, confirm it covers your building and period, and perform
the customer duties it lists.

## Bank rules that may also apply

This is orientation, not legal advice.

| Rule | Why it matters |
|---|---|
| US model risk: [SR 26-2 / OCC 2026-13](https://www.bdemerson.com/article/sr-11-7) | Replaced SR 11-7 on 17 April 2026. Reported to leave generative AI **out** of scope, so do not cite SR 11-7 as current, and ask your model-risk team what it applies to LLMs. |
| Canada model risk: [OSFI E-23](https://www.osfi-bsif.gc.ca/en/guidance/guidance-library/guideline-e-23-model-risk-management-2027-letter) | Takes effect 1 May 2027 and covers AI and machine learning. |
| Canada third parties: OSFI B-10 | E-23 points to it for vendor models; also relevant to colocation. |
| PCI DSS | Only if card data can reach a prompt. Keep it out by design. |

## Known gaps to raise yourself

An auditor will find these, so put them in your risk register first.

1. **Unpatched SGLang flaw.** [CVE-2026-93034](https://www.sentinelone.com/vulnerability-database/cve-2026-93034/)
   (critical, remote code execution) had no confirmed fix when checked on 28 December 2026.
   It is [reported to affect multi-node data-parallel setups](https://threatfrontier.com/articles/sglang-cve-2026-93034-pickle-rce-zmq-pickle-ipc-disabled).
   This kit runs one node per replica and admits only ports 30001 and 30002, both filtering sidecars, which removes
   that path, but the vulnerable code is still in the image. Recheck at every release.
2. **SGLang reveals its admin key** through `/server_info` to any caller with the ordinary key
   (confirmed in the 0.5.23 source). The API sidecar blocks that path. Operators with
   port-forward rights to port 30000 can still reach it, so limit that permission.
3. **Keys are shared, not per user.** Everyone behind the gateway uses one API key. The
   gateway must identify users and log their requests.
4. **Traffic inside the cluster is encrypted between hosts, not end to end.** There is no
   mutual TLS between the gateway and the model.
5. **SL Micro is not on NVIDIA's list** for this GPU Operator. See
   [versions](releases.md#still-needs-proof-at-your-site).
6. **WireGuard is not FIPS-validated.**
