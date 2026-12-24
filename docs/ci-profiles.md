# CI profiles

One standard setup per kind of repo. Decided 2026-12-23. Pick a profile, then:

```bash
scripts/rollout.sh --repo NAME --profile app           # dry run: shows the checks it would add
scripts/rollout.sh --repo NAME --profile app --apply   # opens the PR
```

The script never overwrites an existing `security.yml`. For a repo that has one, edit it to match
`templates/profiles/<profile>.yml`.

## Pick a profile

If a repo fits two, the one lower in this table wins.

| Profile | For | zizmor | semgrep | trivy |
|---|---|---|---|---|
| `notes` | notes, data, documents | only with workflows of its own | no | no |
| `config` | dotfiles, server and machine config | yes | no | Dockerfile or Terraform files |
| `app` | Python or TypeScript tools, not deployed from Actions | yes | yes | Dockerfile or Terraform files |
| `deploy` | deploys, or holds secrets in Actions | yes | where there is code | lockfile, Dockerfile or Terraform files |
| `public` | public, or other repos depend on it | yes | where there is code | lockfile, Dockerfile or Terraform files |

Every profile also gets gitleaks, the repo's own tests, and Dependabot alerts.

## What each check is for

- **gitleaks**: a key or password in the files or history. Any repo can leak one, so it runs everywhere.
- **zizmor**: workflow files that could be hijacked, such as an unpinned action, untrusted text in
  `run:`, or too much access. It never reads app code. It matters most where a workflow holds
  secrets, deploys, or can write. "Workflows of its own" means any besides `security.yml` and `claude.yml`.
- **semgrep**: unsafe patterns in Python and TypeScript code.
- **trivy**: known holes in dependencies, and unsafe settings in Dockerfiles (`Containerfile` too) and
  Terraform. For a lockfile alone, Dependabot alerts report the same kind of problem without using a job.
  It does not read compose files: 0.74.0 found no config files in a repo with three of them (2026-12-24).

## When checks run

- **On every PR.** A new commit cancels the older run. Never cancel a deploy.
- **After a merge: not where branch rules are enforced.** The rules require an up-to-date PR, so it
  already tested the merged files. A repo without them also runs on push to its default branch.
- **No scheduled scans.** Dependabot alerts report new holes between PRs. A new zizmor or trivy
  rule applies from the next PR.
- **Quiet repos wait.** One with no changes for 60 days is upgraded when work on it resumes. This is
  separate from the 90-day tier in `rollout.sh`, which decides who gets AI review.

## Branch rules

For active repos that take changes by PR, once their checks have passed: a ruleset on the default
branch that requires a PR, requires the profile's checks with an up-to-date branch, blocks
deletion and force-push, and has no bypass. Require only checks the profile turns on.

No path filter on a workflow with a required check: a filtered-out check never reports, and the PR stays blocked.

## Cost

Private repos share one monthly allowance; public repos run free. Every job bills at least a minute,
so a short job goes on `ubuntu-slim`, at a third of the price. It has one core, stops after 15
minutes and cannot run containers. When security and minutes conflict, security wins for `deploy`
and `public`, and minutes win for the rest. The target is 2,700 minutes a month out of 3,000.
