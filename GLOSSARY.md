# devops-pipeline

The shared review, security and CI gates that ZrobDev repos call or vendor, so each gate is written and fixed in one place.

## Skill guard

**Skill guard**:
The offline gate that decides whether a skills repo's tree is safe, plain, well-formed text to ship into someone else's agent session.
_Avoid_: linter, validator, content check

**Guard profile**:
One repo's policy for the skill guard: which rules apply there and with which allowed hosts. It is read from the guard's own checkout, never from the tree being checked.
_Avoid_: config, settings, rules file

**Finding**:
One violation the skill guard reports: a path, a rule id and a message.
_Avoid_: error, warning, issue

**Rule id**:
The short stable name of the rule a finding broke, such as `pipe-to-shell` or `base64`.
_Avoid_: check name, code

**Exemption**:
A reviewed waiver of one rule id for one exact path, with a reason. An exemption that matches no finding is itself a finding.
_Avoid_: suppression, allowlist entry, ignore
