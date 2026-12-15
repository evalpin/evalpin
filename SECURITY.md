# Security policy

## Supported versions

evalpin is in the 0.x series. Only the latest minor release gets security fixes.

| Version | Supported |
|---------|-----------|
| Latest 0.x minor release | Yes |
| Older releases | No |

## Report a vulnerability

Use GitHub private vulnerability reporting. It is the only channel.

1. Open the **Security** tab of this repository.
2. Click **Report a vulnerability**.
3. Fill in the form.

Do not open a public issue, discussion, or pull request for a vulnerability.

## What to include

- The evalpin version, the OS, and the Python version.
- The steps that show the problem.
- The impact: what an attacker can do.
- A proof of concept, if you have one.

## Response targets

evalpin has one maintainer. These are targets, not guarantees.

| Step | Target |
|------|--------|
| Acknowledge the report | 3 days |
| Fix plan | 14 days |
| Public disclosure | 90 days after the report |

## Disclosure process

1. You send a private report.
2. The maintainer confirms the problem and works on a fix in a private fork of the advisory.
3. The maintainer requests a CVE through the GitHub security advisory.
4. The fix ships in a patch release.
5. The advisory is published with credit to you, if you agree. This happens at the latest
   90 days after the report.

## Scope

In scope:

- The `evalpin` CLI and library.
- The workflows in `.github/workflows/`.
- The release artifacts on PyPI and GitHub.

Examples: code execution from a crafted config or template, a secret leak, a way to make
`evalpin check` pass a stale recording, a path traversal in recording paths, or a flaw in
the release pipeline.

Out of scope (known limits that the docs state):

- Recordings and score files have no signature. A pull request that changes them is
  trusted content, and the maintainer must review it.
- The limits of the Jinja2 sandbox.
- A malicious pull request that changes the CI files or the gate code. The maintainer
  reads the diff before the merge.
- Flaws in third-party model providers.
- Denial of service with a huge input on your own machine.

## Safe harbor

We welcome good-faith security research. If you follow this policy, the maintainer will
not start legal action against you for that research.

## Verify a release

Each release on PyPI has a build provenance attestation. After the first release, verify a
downloaded file with the GitHub CLI:

```bash
gh attestation verify evalpin-<version>-py3-none-any.whl --repo evalpin/evalpin
```
