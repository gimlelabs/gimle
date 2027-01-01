# Client releases

The three commands ship together as one pure Python wheel. Keep the existing
distribution name for upgrades. Glitnir's checker is installed separately.

1. Update the version in pyproject.toml and run `uv lock`. Review the changes
   to dependencies and the client files listed in scripts/check_wheel.py.
2. Run the README development checks, then `uv build --wheel` and
   `.venv/bin/python scripts/check_wheel.py` with a clean dist directory.
   CI tests a fresh install on Linux and macOS. Download the client artifact
   from the exact main commit that passed both jobs.
3. In the artifact directory run `shasum -a 256 -c SHA256SUMS`. Test with a
   staging account, dedicated keys and a trusted project. Confirm whoami,
   a Glitnir check and an Odin study with a verified objective. Revoke test
   keys afterwards. Repeat a sample check with the previous supported wheel
   in a separate environment to confirm rollback.
4. Tag that commit with v followed by the exact package version. Restrict
   release tags to maintainers. Pushing the tag runs CI and creates a draft
   GitHub release. Compare the draft checksum with the tested main artifact.
   Investigate differences and repeat staging tests before publishing.
5. Publish the reviewed draft manually. Update the hosted download link only
   after verifying the published files. Keep the previous download available.
   To roll back, restore the previous link and restart the clients from the
   previous environment. Never replace files on an existing release.

This workflow does not publish to PyPI or deploy the hosted service.

## File diagnostics in 0.1.65

Use Glitnir 1.4.1 for the paired worker bundle. Deploy receipt support on the
target API before connecting the new worker. Older APIs reject the optional
`first_lean_error` field. When rolling back, switch workers first and drain
their leases before restoring the older API.

## Personal worker recovery in 0.1.67

Deploy version-aware Setup and the managed launcher first. Test legacy
workers with no version header. With the new pair, interrupt an active
check and a Prover run on a local queue, simulate a lost claim response,
and verify that a denied key stops retries. Test managed reinstall before
upgrading users who have an earlier login service.

## Shared imports in 0.1.68

Qualify the client with Glitnir 3.1.1 and deploy support for its legacy
addingZero receipts before updating the download. The file and candidate
protocol remains glitnir.headless/v1. Check both good and bad proofs using
the installed wheels. With separate publisher and reader homes, verify that
the reader accepts signed imports and replays its own declaration. Change
a dependency and check that stale output cannot be reused.

Keep 0.1.67 paired with Glitnir 1.4.1 for rollback. Revert both components
and drain work before rolling back the API.
