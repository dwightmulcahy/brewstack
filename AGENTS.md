# BrewStack
- Use focused Conventional Commits and pull requests; do not publish, tag, deploy, or operate live data as part of development.
- Use synthetic data and disposable hosts for tests. Keep real configuration, secrets and snapshots out of Git.
- Run Compose model validation and the Python tests before requesting review.
- Verify native AMD64/ARM64 runtime separately from static validation. Never lower security gates to pass a check.
