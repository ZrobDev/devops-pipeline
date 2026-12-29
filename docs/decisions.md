# Decisions

Settled by a grilling session on 2026-10-04. Supersedes the 2026-09-04 plan
(`~/.claude/plans/wise-mapping-parrot.md`, approved, never executed): its tool
choices, its "dropped" list and its YAML were carried over. What changed: the
home repo is this one (not `ci-templates`), there are 34 non-archived private
repos (31 active), an on-demand Claude reviewer was added, and the client v2
doc was dropped.

## The stack

| Layer | Choice | Cost |
|---|---|---|
| Secrets | gitleaks, full history, every repo, hard fail. Checksum-verified release binary, not `gitleaks-action` (which downloads its binary unverified). | $0 |
| Workflow lint | zizmor, every repo with workflows of its own, medium+ fails. | $0 |
| SAST | Semgrep CE `p/security-audit`, Python/TS repos, only ERROR fails. Per profile: `ci-profiles.md`. | $0 |
| Dependencies | Dependabot alerts on every repo; version-update PRs only on active repos. Trivy (pinned binary) where lockfiles, Dockerfiles or Terraform files exist; CRITICAL/HIGH with a fix available fails (`--ignore-unfixed`: a CVE with no fixed version is unactionable, so it is not part of the bar). | $0 |
| AI review, automatic | Codex connector (ChatGPT Plus), on open / ready-for-review. | already paid |
| AI review, on demand | `anthropics/claude-code-action` on the Claude subscription (`CLAUDE_CODE_OAUTH_TOKEN`), fired by an owner's `@claude` comment. Comment-only. | already paid |
| Local | `/delegate-review`, `/delegate-security`, `/finish-feature`, `/ci-triage`, pre-push gitleaks hook. | flat plans |
| Merge gate | You, with branch rules on active repos that take changes by PR. | GitHub Pro |

## Why each decision

- **One repo for the suite.** One version tag, one place to look. Callers pin
  `@v1`, a moving tag on a repo only you can push to. SHA-pinning your own
  private template is maintenance without security. Third-party actions are
  always SHA-pinned.
- **Codex automatic, Claude on demand.** Most code here is written by Claude.
  A reviewer from the same model family shares its blind spots, so the
  automatic first review is a different family (GPT). Claude's pass earns its
  place by checking conformance with `AGENTS.md` and repo rules, and is
  on demand so it cannot drain the subscription you code with.
- **Claude is comment-only.** With push rights, any text in a PR (diff, body,
  a dependency's README) becomes a prompt-injection path into a job holding a
  write token. Enforced by the token (`contents: read`), not by the prompt.
  The prompt is fixed, so comment text is a trigger, never instructions.
- **Tiers.** All repos get the security gates; only active repos get AI review,
  Dependabot PRs and the token. Dormant repos produce alerts, not PRs.
- **Branch rules on private repos** (2026-12-23). Reverses "Stay on GitHub Free": the account
  is now on Pro, so a red check can block a merge. It also makes the
  after-merge run redundant, which saves minutes.
- **Five profiles** (2026-12-23). Similar repos get the same checks: `ci-profiles.md`.
  zizmor is off where the only workflows are this suite's own callers, because
  they are audited here.
- **gitleaks and zizmor run on `ubuntu-slim`** (2026-12-23). Both finish in about
  10 seconds, but every job bills at least a minute, and the 1-core runner costs
  $0.002 a minute against $0.006. semgrep and trivy stay on `ubuntu-latest`: they
  are heavier and few repos turn them on.
- **Debugging is local.** `/ci-triage` costs no Actions minutes and no quota.
  CI auto-triage would spend both on every red run.

## Rejected, and why

| Option | Why not |
|---|---|
| Qodo (SaaS, formerly Qodo Merge) | Pricing page (2026-10-04) shows only a trial; self-hosting is Enterprise-only; another third party reading private code. "Self-hosted Qodo" in practice is PR-Agent, below. |
| SonarQube Cloud | Free tier exists (50k LOC), but another third party with private-code read; ruff/shellcheck cover the estate. |
| CodeRabbit | Free tier on private repos is summaries only. Uninstall after the trial. |
| `trivy-action` / `setup-trivy` | Compromised 2026-02-28 and 2026-03-19 (GHSA-69fq-xp46-6x23). Binary only, checksum-pinned, from an immutable release. |
| SARIF upload / Security tab | Needs GitHub Code Security on an org Team/Enterprise plan. Findings go to the job log and step summary; the exit code is the gate. |
| Dependabot auto security-fix PRs | Alert fatigue across 34 repos. Turn on per repo if wanted: `rollout.sh --repo NAME --security-fixes --apply`. Opted in 2026-10-04: the trivy-red repos, because version updates only start once the red rollout PR merges and dormant repos never get them. |
| CI auto-triage with Claude | Minutes and quota on every red run; `/ci-triage` does it locally. |
| Claude pushing fixes | See "comment-only" above. |

## Known gaps

- **The merge deny is a guardrail, not a boundary.** Claude Code and OpenCode deny
  `gh pr merge`, `gh <global flags> pr merge` and `gh api …merge…` (the `-R` form slipped
  past the first pattern; found in review, fixed, verified live). It stops an agent merging
  by accident or habit. It cannot stop a determined one: the gh token itself can merge, and
  a command can be spelled many ways. Codex CLI has no per-command deny at all. Do not give
  a Codex session a token that can merge.
- **zizmor `ref-confusion` is off.** It must list branches of this private repo,
  which a caller's `GITHUB_TOKEN` cannot read, and it aborts the whole run
  rather than warning. Every other online audit stays on. Config: `zizmor.yml`
  (here) and the inline copy in `security.yml` (callers).
- **A caller's own `zizmor.yml` is ignored** in CI, because `security.yml` passes `--config`.
- **No selftest job runs trivy's fail path.** `fixtures/` holds no lockfile or
  Dockerfile; `pins` only proves the binary resolves. A change to the trivy
  flags is verified by hand against a red caller (2026-10-04: `--ignore-unfixed`
  checked on 12 red repos, all still exit 1; it dropped 2 of ~200 findings).
- **Dependabot cannot read this private repo**, so it never bumps the
  `@v1` line in callers. That's fine because the tag moves.

## gh-secure

`gh extension install GitHubSecurityLab/gh-secure --pin a04d1c144f5d1b63a8aa5cd7946e8ceafa709a2a`
(HEAD of 2026-10-02; the repo has a single tag).

- `gh secure status --repo ZrobDev/<r>`: read-only audit. Run it on any repo before changing its visibility.
- `gh secure --dry-run --repo ZrobDev/<r>`: shows what it would turn on.
- What it turns on: branch protection, private vulnerability reporting, secret
  scanning with push protection, Dependabot, CodeQL. On **private repos under
  GitHub Free only Dependabot applies**, and `rollout.sh` already does that. The
  rest is the payoff for any repo you later make **public**: run
  `gh secure --repo ZrobDev/<r>` right after flipping it.

## PR-Agent (optional third reviewer, not deployed)

MIT, community-owned since Qodo donated it (v0.47.0, 2026-10-02). It needs a
pay-per-token key; subscriptions cannot back it. Turn it on only if Codex quota
runs out or Codex reviews prove shallow across 10+ PRs. Then:

- An OpenRouter key with a hard spend cap (≈$5/month) at Doppler
  `fleet/prd OPENROUTER_KEY`, pushed per repo like the Claude token.
- `/describe` only by default (cheap model); `/review` on demand.

```yaml
# .github/workflows/pr-agent.yml (caller repo)
name: PR-Agent
on:
  pull_request:
    types: [opened, ready_for_review]
permissions:
  contents: read
  pull-requests: write
  issues: write
jobs:
  pr-agent:
    if: github.event.pull_request.user.type != 'Bot'
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: docker://pragent/pr-agent@sha256:31b9aac6ab067bada9a0c1b001d30ebc500ea4487e00a93c18c59b9ef5fa66db # 0.47.0-github_action
        env:
          GITHUB_TOKEN: ${{ github.token }}
          OPENROUTER.KEY: ${{ secrets.OPENROUTER_KEY }}
          CONFIG.MODEL: openrouter/<cheap-model-id>
          CONFIG.FALLBACK_MODELS: '[]'
          CONFIG.RESTRICTED_MODE: "true"
          GITHUB_ACTION_CONFIG.AUTO_DESCRIBE: "true"
          GITHUB_ACTION_CONFIG.AUTO_REVIEW: "false"
          GITHUB_ACTION_CONFIG.AUTO_IMPROVE: "false"
```

Re-verify the digest (`hub.docker.com/r/pragent/pr-agent/tags`) and the env
names against docs.pr-agent.ai before enabling.

## Skill guard

Settled by an architecture review on 2026-12-02. `scripts/skill_guard.py` is the one copy
of the skill guard (terms in `GLOSSARY.md`) for data-engineering-skills, devops-skills and
a private skills repo, which until then each kept their own drifting copy.

- **It lives here** because all three repos already trust this repo for `security.yml`.
- **Each repo vendors it byte for byte**, pinned by commit and sha256, and its `validate.py`
  checks the pin, so a fix can only land here. Not fetched in CI: the fork-PR procedure runs
  the guard offline from a checkout. Not a submodule: friction on every clone and fork PR.
- **Policy comes from the guard's own directory**, never from the tree it checks, so main's
  policy applies when a maintainer runs it on a fork PR's tree.
- **A guard profile can only switch rules off**, and only those in `SWITCHABLE`. A missing
  profile switches nothing off.
- **Repo-only checks stay in each repo's `validate.py`**: marketplace and CHANGELOG parity,
  `vendors.toml`, `agents/` model pins, the vendor tree's `SHA256SUMS`, the 20-skill cap.
- **The break-the-guard suite lives here once** (`tests/test_skill_guard.py`, run by
  selftest). Each repo keeps only tests for its profile, its local rules and its pin.
- **A guard bump is manual**, a procedure in each repo's AGENTS.md: Dependabot cannot bump a
  vendored file, and no bump script until the manual steps cause a problem.

## Facts these decisions rest on

Verified 2026-09-04 (F1–F10 in the old plan) and re-verified or added 2026-10-04:
- As of 2026-12-23 the account is on GitHub Pro: 3,000 Actions minutes a month for private repos, branch rules on private repos, no SARIF there. Public repos run free.
- Private reusable workflows are callable from the same user's private repos (Settings → Actions → Access → "repositories owned by the user"). `secrets: inherit` is org-only, so secrets are passed explicitly.
- `claude setup-token` issues a one-year OAuth token. claude-code-action v1.0.241 is commit `cab360f6565aa35a51d6ce9e43f1f4287c0a32ea`.
- Codex honors an `AGENTS.md` section named `## Code Review Rules`.
- PR-Agent supports OpenAI, Anthropic, OpenRouter, Ollama and OpenAI-compatible endpoints via LiteLLM, with no subscription OAuth.
- Pinned: gitleaks 8.30.1, trivy 0.74.0, zizmor 1.30.0, semgrep 1.176.1, actions/checkout v7.0.1 (`3d3c42e5…`). Newer releases existed at rollout (zizmor 1.30.1, semgrep 1.179.0, trivy 0.75.0); bump via the runbook procedure.
