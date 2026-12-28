# Pull Request

<!--
PR TITLE: write a short, meaningful summary of the change as a whole, in the
imperative mood - don't leave the auto-filled first-commit message. Examples:
  * Add recurring radar auto-confirm flow
  * Fix FX rate lookup for dates before the earliest quote
  * Harden CSV export against formula injection
Individual commits should still follow Conventional Commits (see
CONTRIBUTING.md); on merge/rebase those commits drive the release changelog.
-->

## Type of change

<!-- Please check all that apply - this drives the PR's type labels. -->

- [ ] **Bug fix** (fixes an issue in tracking, conversion or export behaviour)
- [ ] **Feature** (adds new tracking capability or page)
- [ ] **Enhancement** (improves existing conversion, cron or UI behaviour)
- [ ] **Refactor** (restructures code without changing behaviour)
- [ ] **Breaking change** (changes existing data schema or API)
- [ ] **Security** (security-related fix or hardening)

## Description

### Why is this change needed?

<!-- Explain the motivation and context for this change -->

### Related Issues

<!-- Link issues: "Fixes #123", "Closes #123", or "Relates to #123" -->

## Testing

<!-- Describe how you tested your changes -->

- [ ] `uv run poe check`
- [ ] `uv run --with prek prek run --all-files`
- [ ] Manually exercised in `uv run poe serve:dev` (UI-facing)

## Checklist

<!-- Ensure all applicable items are completed before requesting review -->

- [ ] Code follows project style guidelines
- [ ] Self-review completed
- [ ] Linter and tests pass (`uv run poe check`)
