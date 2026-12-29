---
name: falter-checks
description: Choose read-only search and validation commands in a Falter checkout.
---

Use the checkout's tools. For a tracked-source search, pass quoted pathspecs to Git, for example
`git grep -niE 'publish_pypi|pypi' -- '*.md' '*.py' '*.toml' '*.yml'`.
This skips virtual environments and build products. Use a filesystem search when untracked files matter.
