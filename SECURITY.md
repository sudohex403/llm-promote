# Security policy

LLM-Promote is experimental release-checking software. It is not an independent
attestation, a vulnerability scanner, or a guarantee that an AI application is
safe. The latest experimental release is the preferred version for reporting
issues; no support or remediation-time SLA is promised.

## Reporting a vulnerability

Use the repository's **Security → Advisories → Report a vulnerability** private
reporting form when it is enabled. If it is unavailable, contact the maintainer
privately through a known channel; do not open a public issue containing
sensitive findings. Include the affected version, sanitized reproduction steps,
expected and actual behavior, and the impact you observed. Never include live
credentials, confidential prompts, private response evidence, customer data, or
unredacted infrastructure identifiers.

## Safe use and trust boundaries

- Treat policies, manifests, baselines, test datasets, external evidence,
  deployment identities, and release reports as trusted release inputs. Protect
  their sources and approved hashes from candidate changes. An embedded
  report checksum is not authentication.
- Use reviewed code in a restricted CI environment, staging-only credentials,
  explicit time/request budgets, and endpoints without real-world side effects.
  Never expose live secrets to unreviewed pull-request code. For the optional
  legacy live workflow, configure the protected `llmp-staging` environment,
  main-only deployment policy, scoped credentials, and approval controls before
  setting `LLMP_LEGACY_STAGING_READY=true`. Leave it disabled by default.
- Private response evidence and legacy traces can retain sensitive data.
  Keep them out of public issues, artifacts and Git history; use synthetic cases.
- Fault drills are for controlled staging environments. The loopback fault
  proxy forwards calls using operator-configured credentials; do not expose it
  to untrusted users or public networks.
- Keep promotion receipt signing keys private. The receipt is time-limited
  HMAC authentication, not a one-time token or independent supply-chain
  attestation. Verify the actual immutable artifact immediately before deploying
  and protect the signing, verification, and deployment steps.

See [promotion integrity](PROMOTION_INTEGRITY.md) and the
[release contract](docs/RELEASE_CONTRACT.md) for detailed requirements.
