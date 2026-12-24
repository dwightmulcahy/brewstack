# Historical standalone application image rehearsal

This CI-only fixture runs after generating real native synthetic snapshots
using the pinned historical app payloads. Both upgrade and rollback paths
are separately restored from the same sealed old-version archive before
starting any container. The exact old and new image references and OCI
revision checks are the same as the [historical payload-level test](UPGRADE-ROLLBACK.md).
Old images lacking mounted-secret support are fixture-only, not production
candidates.

On GitHub-hosted native Linux AMD64/ARM64, the new default BrewCRM and
BrewForecast container entry points must start and pass their own health
checks on the upgrade path, and the exact old versions must pass the same
checks on the independent rollback path. Networking is disabled, no host
ports are exposed, root filesystem is read-only and capabilities are
dropped. Each container is stopped and removed before any other writer
accesses its mount. Only fixture directories temporarily receive the
images' default UID/GID ownership. No production secrets, network,
volume, images other than these explicitly pinned app references, or data
are consulted.

Schema version, BrewCRM receipt index, encrypted settings/account/fixture
upload, Forecast stock and history, old version rollback, and original
sealed backup integrity are checked after startup. The CRM business and
encrypted settings checks use the existing isolated payload-level verifier
after observing the container's actual on-disk schema.

This tests standalone image startup and migration, not a complete
cross-service historical Docker Compose deployment, an actual installed
baseline, current proxy digest acceptance, vulnerability scan approval of
the historical versions, or physical QNAP readiness.
