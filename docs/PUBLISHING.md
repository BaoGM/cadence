# Release checks and rollback

Prepare a release from an approved commit on the platform branch. Windows uses `main`. Linux uses `feature/linux-port`. The manual Windows job only runs on `main`. Use the Linux instructions in [BUILD.md](BUILD.md) for native packaging.

1. Review the diff, licensing, third-party notices and corresponding source archives. Verify the pinned action commits in their upstream repositories. Review each dependency update and its provenance before accepting a new hash.
2. Check the owner’s two-factor authentication, collaborators, token scopes, deployment keys, installed apps and default workflow permissions. Confirm who can publish a release and who controls any signing key. Keep signing access separate. Use the private channel in [SECURITY.md](../SECURITY.md) for reports.
3. Scan all refs intended for publication with Gitleaks and full redaction. Investigate every finding without copying sensitive values into reports. Check that the exact source list matches the Git index. Run the packaging tests and inspect the resulting archives for private data, local paths and unexpected files.
4. Build unsigned artifacts without signing credentials. On Windows, the manual job accepts no input and transfers six specific files for review. Keep raw failure logs local. Confirm the commit, test results, hashes and source archives, then test installation, upgrade and removal on a clean system.
5. Approve signing and publication separately. A Windows update descriptor signs the channel, version, ZIP size and SHA-256 digest. It does not confer Authenticode on the executable or installer. Keep private keys outside Git and CI. Verify the published files against approved hashes and the update signature before announcing a download.

[GitHub Actions security guidance](https://docs.github.com/en/actions/reference/security/secure-use) covers minimum permissions and immutable action references. Before enabling [immutable releases](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases), test the draft, approval and withdrawal procedure. Release files and tags become fixed at publication.

For a faulty release, keep the source tag and its matching source archives accessible. Mark the release as withdrawn, explain the issue and direct users to a verified previous release. Do not replace a binary under an existing checksum or rewrite public history. Keep a project backup before testing an older version against a newer project format.

If a credential is exposed, revoke it first. History cleanup, force pushes and remote deletions require separate approval. Removing a file locally is not credential revocation.

## Windows build dependencies

Keep the [complete corresponding sources](https://github.com/BaoGM/cadence/releases/download/build-inputs-232beb46d559842e/Cadence-build-sources.zip) available alongside the [Windows build runtime](https://github.com/BaoGM/cadence/releases/download/build-inputs-232beb46d559842e/Cadence-Windows-runtime.zip) at no extra charge. Provide the source link beside the runtime link in the release description. Mark the dependency release as a prerelease, exclude it from the latest application release and leave out all application update descriptors. The runtime includes the FFmpeg license and notices, a source pointer and the OpenSSL source, recipe and license.

Before retiring any application download, verify that both dependency downloads match the sizes and SHA-256 values committed in `packaging/windows-inputs.json`. Test `python packaging/fetch_windows_inputs.py` from a fresh checkout and run the manual Windows workflow on the approved revision. It takes no URLs or credentials. Keep earlier source tags, source archives and checksums available. Never replace a signed ZIP under its existing name.
