# Synthetic CI resource samples

The native Compose workflow captures a small read-only resource report on each
architecture. The source revision and architecture are identified by the
workflow run and artifact name, not written into the report. The measurement
does not query QNAP hardware or a running production stack.

- **Cold start:** elapsed time for the first successful Compose `up --wait`
  on this fresh, empty fixture after its source images build. This includes
  waiting for container health checks. It excludes image build time, and is
  not a restart benchmark or a measurement of application startup alone.
- **Idle resources:** up to three read-only Docker stats observations on each
  service, beginning after the initial health checks and before the smoke
  workload. Docker-reported CPU percent may exceed 100% on multiple cores.
  The report stores sample count, median CPU %, median memory bytes, and
  maximum observed memory bytes. These are samples, not peak RSS.
- **Sequential request latency:** up to three successful samples of the CRM
  health response, authenticated empty Forecast catalog, and actual v2
  projection through CRM and private HTTPS. The projection uses a synthetic
  empty, stale-POS database; it does not simulate wholesale load or POS sync.
  Latency includes local TLS, response parsing, and the proxy path. The
  report stores median and maximum successful per-request duration, not
  throughput or percentiles for the sequential measurements. An unavailable metric has zero samples or is
  omitted; it is not reported as zero latency or zero resource use.

- **Bounded mixed requests:** four rounds of up to three concurrent read-only
  fixture requests using those same three authenticated/health probes. Reports
  attempted and successful counts, median/maximum successful per-probe latency,
  and successful requests per second across the entire batch (including
  scheduling overhead and failures). A failed probe never produces synthetic
  latency. This measures a small repeatable contention scenario on an empty,
  stale-POS fixture, not a production workload or a throughput/capacity guarantee.
  No extra external endpoint or traffic is enabled.

The artifact contains only numeric measurements and fixed service/check names.
It does not include container IDs, image references, body content, credentials,
Docker logs, host paths, IP addresses, or exception details. The report
has no automatic alerts or performance pass thresholds. Run sufficient
repeatable measurements under representative workloads before changing QNAP
resource limits. Production analytics, backups, migration, multiple users,
CPU/RAM saturation, and long-running POS workload benchmarking remain separate.

For a host-local synthetic run, use the same native runtime prerequisites
in [Compose runtime](COMPOSE-RUNTIME.md) and append
`--resource-output ./brewstack-resources.json` to the test command.
