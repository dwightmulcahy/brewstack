# Compatibility and acceptance ledger

| Component | Verified public image | Supports this stack's required file-backed secrets? |
|---|---|---|
| BrewCRM | `ghcr.io/dwightmulcahy/brewcrm:0.8.0@sha256:5613f6b797b54b20f8872f06ba7fded0603c6cc4f002f20e871969743e35fce0` | No, requires a subsequent owner-published release |
| BrewForecast | `ghcr.io/dwightmulcahy/brewforecast:0.2.0@sha256:38bbd52034ff0925bedc3851c12e1e9acf667a9e9b27c48fc9569ac7914a8297` | No, requires a subsequent owner-published release |
| Caddy | `caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0` | TLS config exercised using the 2.11.9 standalone binary |

Both app registry index digests were independently verified for Linux AMD64
and ARM64. Manifest availability is not runtime validation. BrewForecast
0.2.0 includes projection v2; 0.1.2 does not. No production image version with
the required secret-file work is assumed or prefilled.

- Verified locally: base/POS/dev Compose models; real Caddy routing, TLS,
  forwarding protections and negative cases; storage and backup verification
  against disposable fixtures. Real app HTTPS contract verified separately.
- Requires CI repository setup: merge and protect the BrewStack configurations,
  run full stack on AMD64 and native ARM64 using approved app revisions, scan
  both app and proxy images, verify read-only runtime and secrets isolation in
  actual Docker, and verify operational thresholds.
- Not yet implemented or fully accepted: coordinated native backup creation and
  retention, migration preserving all business invariants, safe tested upgrades
  and rollback, monitoring, dashboard, resource baselines and physical QNAP
  compatibility. A backup drill does not prove live migration or recovery.
