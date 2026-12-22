# Promotion integrity (v0.17, experimental)

A passing staging test is not sufficient when a subsequent deployment can use a different container image or configuration. This optional extension records a protected release intent, authenticates a short-lived receipt for a passing candidate report, and validates the artifact and declared deployment configuration immediately before deployment.

This is not a deployment engine, artifact signing service, provenance verifier, authorization system, or independent attestation of the application that actually answered the test requests.

## Workflow

```text
Build immutable artifact
        |
        v
Capture known-good baseline --> Protected intent (policy, baseline pin,
        |                       artifact+component hashes, target, run ID)
        v
Deploy candidate to isolated staging; observe actual staging artifact digest
        |
        v
release-check (same workload/policy, trusted baseline, candidate manifest)
        |
        +-- BLOCK / error --> STOP
        |
        v
Protected issuer: trusted report hash + observed staging digest + intent
        |
        v
Authenticated short-lived receipt
        |
        v
Protected deploy job: verify receipt, expected intent, actual artifact digest,
                      actual declared component manifest
        |
        +-- BLOCK / error --> STOP
        |
        v
Deploy only the verified immutable artifact; confirm actual deployment
```

The original gate and new agent checks are unchanged. Receipt issuance requires a completed, fresh, passing candidate report using a distinct prior approved baseline and relative comparison gates. A baseline capture, a failed gate, incomplete gate/sample evidence, or an artifact/manifest mismatch cannot yield a receipt.

## Try it locally

```bash
python examples/v017_promotion_demo.py
```

The demo generates a synthetic baseline, a passing candidate, and a candidate with a deliberately incorrect answer. It creates a fresh random demo-only key in memory and checks both staging and intended deployment artifacts by reading local files. It also tests a wrong destination, a different deployment ID, changed prompt fingerprint, altered report, altered or expired receipt, missing key and wrong key. No cloud, real model, or production deployment is involved. Reports are written to a fresh directory under `baseline-report/`.

## Integrate into protected CI

The following is an illustrative Bash workflow, not a complete production deployment implementation. Each input must be established by trusted CI steps, not accepted from an untrusted candidate branch. Load the normalized policy from an **approved** protected source. Pin the previous approved baseline report and retain its hash in separately protected storage. The same policy and baseline must be used for candidate testing and receipt issuance. Ensure the deployed staging instance is stable throughout the test, with the expected immutable artifact; observe its actual digest with trusted deployment tooling. A declared digest produced by the candidate application alone is insufficient.

### 1. Build the intent

Obtain the immutable artifact digest (e.g., an OCI image manifest SHA-256, not a tag) and the actual immutable release component descriptors from trusted build/deployment tooling. Include model, prompt, retrieval, agent workflow and infrastructure fingerprints when applicable. They are caller-declared hashes, not remote proof.

```bash
llm-promote deployment-manifest --revision "$CANDIDATE_REVISION" \
  --component-digest "artifact=$CANDIDATE_IMAGE_DIGEST" \
  --component prompt=reviewed-system-prompt.txt \
  --out candidate-manifest.json

llm-promote promotion-intent --config approved-policy.yaml \
  --deployment-manifest candidate-manifest.json \
  --baseline-sha256 "$APPROVED_BASELINE_SHA256" \
  --destination retail-prod-us-east-2 --deployment-id "$PROTECTED_RUN_ID" \
  --out intent.json
```

The intent contains the service, tested environment, destination, unique deployment ID, revision, immutable artifact digest, manifest digest, normalized approved policy hash, and approved baseline file hash. It is **not approval**. Protect it against modification and obtain the expected intent independently on the deployment side.

### 2. Test the staged candidate

```bash
llm-promote release-check --config approved-policy.yaml \
  --revision "$CANDIDATE_REVISION" \
  --deployment-manifest candidate-manifest.json \
  --baseline approved-baseline/report.json \
  --baseline-sha256 "$APPROVED_BASELINE_SHA256" \
  --baseline-revision "$APPROVED_BASELINE_REVISION" \
  --out candidate-report
```

When the policy requires qualification or external evaluation, provide their required options as usual. Stop on every nonzero exit. Preserve the exact ordinary redacted `report.json` bytes (not the optional private diagnostic report). Its trusted SHA-256 must be obtained and passed through protected CI storage/steps; hashing arbitrary candidate-supplied bytes is not independent trust.

### 3. Issue an authenticated receipt

Run only in a protected, trusted issuer that checks the test run and staging identity. Read the observed staging image digest from trusted infrastructure APIs, verifying it stayed unchanged during the tests. Set `LLM_PROMOTE_RECEIPT_KEY` from your CI secret store: 32 cryptographically random bytes encoded as 64 hexadecimal characters. Do not put the secret in command-line arguments, workflow source, logs, reports or untrusted PR jobs. Validate the reviewed workflow and pinned code being executed before granting access to secrets.

```bash
llm-promote promotion-issue --report candidate-report/report.json \
  --report-sha256 "$TRUSTED_REPORT_SHA256" \
  --intent intent.json --staged-artifact-digest "$OBSERVED_STAGING_IMAGE_DIGEST" \
  --ttl-seconds 900 --out promotion-receipt.json
```

With local immutable files instead of remote images, use `--staged-artifact-file PATH` to hash the bytes. The receipt authenticates the intent, actual supplied staging artifact digest, exact report hash, workload and contract hashes, and bounded issuance/expiry times. The secret is not included in the receipt. TTL defaults to 15 minutes, maximum 60 minutes. Reports must have completed within the previous hour, and receipt expiry is capped at report completion time plus one hour. A 30-second tolerance is used for future clock skew; use synchronized, trusted CI clocks.

### 4. Verify immediately before deployment

The protected deploy runner independently obtains the trusted expected intent, resolves the actual image digest that will be deployed, and generates the declared component manifest from the final deployment inputs. Do not generate these expected values by copying the receipt.

```bash
llm-promote promotion-verify --receipt promotion-receipt.json \
  --intent protected-intent.json \
  --deployment-manifest actual-deployment-manifest.json \
  --artifact-digest "$ACTUAL_DEPLOY_IMAGE_DIGEST"
# Continue ONLY after exit 0; deploy the exact immutable digest checked above.
```

Alternatively, use `--artifact-file PATH` to compute the actual file hash without loading the full file into memory. When deploying containers, reference the immutable digest, not a mutable tag. Keep all deployment inputs immutable between verification and deployment; verify the resulting deployment through trusted platform tooling.

| Exit | Meaning |
| --- | --- |
| 0 | Intent written, authenticated receipt issued, or receipt verification passed, depending on command |
| 1 | Valid input failed a promotion check; do not deploy |
| 2 | Invalid/missing evidence or configuration, including missing key; do not deploy |

Output files are written only to new paths. A prior receipt must not be reused on command failure. Use fresh job-scoped artifact paths.

## Security limits

- Uses standard-library HMAC-SHA256 authentication with a shared secret and constant-time MAC comparison. Both issuer and verifier possessing that secret can mint receipts. Restrict both to trusted jobs, separate trust between services/destinations, rotate/revoke keys through the secret store, and consider asymmetric signing or managed signing for stronger separation.
- The issuer sees a report and a **caller-supplied** staging artifact identity. It does not independently attest how the report was generated or which code served HTTP requests. A compromised runner can misrepresent evidence. Require trusted build, deployment, runner and report storage controls. This tool does not claim SLSA conformance, attest to provenance, or replace existing signature verification.
- A valid receipt can be replayed within its lifetime **for that same intent**. A protected per-run unique deployment ID limits unintended cross-run reuse, but replay prevention requires CI idempotency/consumption state or deployment controls. No online revocation or single-use ledger is implemented.
- The receipt cannot detect undeclared runtime state changes. Test and verify immutable prompts, models, workflow, retrieval indexes, infrastructure and configuration where relevant. Stage and production environments should have comparable semantics; explicitly review differences. Do not include secrets or sensitive data in identifiers, manifests or receipts.
- This CLI verifies data and exits; it does not enforce that a later deployment really occurs or uses what was checked. Configure a mandatory protected verification step, prohibit bypass, pin the code and actual artifact digest, and verify deployment afterward.

Python HMAC reference: https://docs.python.org/3/library/hmac.html. For broader independently verified supply-chain provenance and expected-artifact verification, see https://slsa.dev/spec/v1.2/verifying-artifacts.
