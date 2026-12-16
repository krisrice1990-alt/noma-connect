# Repository automation

This follows Wheemer/tuya-recordings' maintenance setup, adapted for NOMA Connect.

- Dependabot checks Python requirements weekly on Mondays at 6:00 AM Newfoundland time and GitHub Actions at 6:30 AM. Python updates are grouped; CodeQL action updates are grouped together. Each ecosystem is limited to five open update PRs. The existing Home Assistant patch and Ruff minor ignore rules are retained from that repository.
- CodeQL analyzes Python on main pushes, pull requests to main, weekly, and manual dispatch.
- Dependency Review checks dependency changes in pull requests.
- OpenSSF Scorecard runs on main pushes, weekly, and manual dispatch. Publication is limited to main. Its findings are uploaded to GitHub code scanning.
- Release Drafter maintains an unpublished draft on main pushes. Entries include the change title, PR and contributor; it does not publish a release or upload release assets.

New security/bot actions and checkout are pinned to verified upstream commits.
Dependabot monitors requirements-test.txt and workflow action references; custom
Home Assistant manifest requirement strings still require maintainer review.
No signing keys or additional repository secrets are required for this setup.

Dependabot starts from the configuration on the default branch. Scheduled and
main-push workflows become active once merged. Scorecard publication and Release
Drafter are not exercised by pull-request checks.

The repository owner manages GitHub-side settings such as Dependabot alerts,
security updates, code scanning, workflow policies, and branch rules.

Dependency Review requires GitHub dependency graph/review access and the repository
Actions variable `DEPENDENCY_REVIEW_ENABLED=true`. The workflow runs on pull
requests when that variable is enabled.
