# Decisions and transition plan

ADR-001 — **Accepted design constraint (user)**: Elemental/OS Manager + Rancher is the sole
OS/RKE2 lifecycle workflow. Elemental handles registration/images; Rancher/System Agent handles
cluster plans. Ansible and direct host installers are excluded. Consequence: an independent
management plane and its own restore path are prerequisites.

ADR-002 — **Proposed demo sizing**: Qwen3.6-27B BF16, 1x80 GiB GPU, TP=1, context 4096,
concurrency 2, one replica and Recreate. Consequence: downtime during upgrades/faults, no HA or
long-context capability claim. Validate measured memory and quality; owner LLMOps.

ADR-003 — **Proposed storage/security**: independently verified immutable model snapshot,
read-only existing PVC and restricted non-root runtime. No runtime egress or downloads. Resolve
CSI/local-PV details and runtime image compatibility; owner Platform + Security.

ADR-004 — **Proposed access**: private ClusterIP and operator localhost tunnel for synthetic
single-tenant demo. No enterprise gateway, cross-tenant cache, public endpoint or financial action.
Gateway/OIDC/quota requirements block expanded client access; owner Security.

ADR-005 — **Open support decision**: candidate newest upstream versions are not an approved
support intersection. Record OS/driver/firmware/Rancher/Elemental/RKE2/GPU Operator versions,
support URLs, actual test evidence and any downgrade to a supported minor; owner Platform.

ADR-005 update (28 December 2026): the version combination is now checked by `scripts/compat.py`
against vendor sources. Hardware and OS support remain open.

ADR-006 — **Accepted: Kubernetes 1.36 line.** RKE2 1.37 cannot be used with Rancher 2.15 or
Argo CD 3.5. Rancher 2.16.0 supports 1.37 but is a first release. Consequence: one more minor
upgrade in 2027; the checker already accepts that target. See [versions](releases.md).

ADR-007 — **Accepted: one code base, two profiles.** The fleet profile adds requirements and
never relaxes a demo protection. Consequence: a fix reaches both.

ADR-008 — **Accepted: spread by rack, replace in place.** GPUs are too costly to keep idle for
rolling updates, so updates run one replica short. Consequence: slower rollouts; plan capacity
for N-1 replicas during every update.

ADR-009 — **Implemented, Security approval pending: WireGuard for pod traffic.** Encrypts host-to-host traffic without
certificates to manage. Consequence: not FIPS-validated and costs some CPU; owner Security.

ADR-010 — **Accepted: SGLang keys required in the fleet profile.** SGLang's control endpoints
are open when no key is set. Consequence: a Secret must exist before the first rollout, and
user-level identity stays the gateway's job.

ADR-011 — **Accepted: clients never reach SGLang directly.** `/server_info` discloses the admin
key, so a sidecar on port 30002 passes only inference paths. Consequence: a new SGLang path must
be added to `api_proxy.py` on purpose; streaming overhead must be measured on real hardware.

Transition work packages: W1 validate management/hardware; W2 enroll physical hosts and RKE2;
W3 GPU/model/runtime; W4 live smoke and monitoring; W5 recovery/handoff. W6 uses the fleet
profile for three-server HA, a CPU pool and many replicas; a private gateway, SLOs and identity
are still separate scope. W7 adds
portal/registry/trace export and production governance. Dependencies flow W1 through W5; do not
make Backstage or external telemetry a serving prerequisite.
