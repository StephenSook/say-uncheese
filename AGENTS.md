# Build guide for coding agents

- Python 3.12 for services and tests. TypeScript for the web client. Swift and Kotlin for the apps. Rust for the card core.
- Run `bash scripts/install_hooks.sh` once after cloning.
- Every change ships with a test that failed first. Tests that need a live gateway or a network carry the `live` marker; under CI they fail, never skip.
- Keep keys out of the repo. Local keys live in the OS keychain; server keys in the host's secret store.
- Commit messages carry no co-author or "Generated with" lines. The commit-msg hook and CI enforce this.
- Prose in the repo uses plain words and no em dashes.
