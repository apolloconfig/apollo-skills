---
name: apollo-java-release
description: Automate Apollo Java formal release operations end-to-end with a single command and explicit human checkpoints. Use when preparing a non-SNAPSHOT Apollo Java release, creating release PR/tag/workflow/discussion, relying on Sonatype Central auto-publish via Maven plugin, and opening the post-release SNAPSHOT PR.
---

# Apollo Java Release

Run this skill when you want to execute the Apollo Java formal release workflow in a controlled and resumable way.

## Workflow Contract

- Work only in the current directory.
- Require current directory to be Apollo Java repository root (`apollo-java` + root `pom.xml` artifactId `apollo-java`).
- Require at least one git remote URL to normalize to `github.com/apolloconfig/apollo-java`.
- Require an explicit checkpoint confirmation before each external publish action.
- Persist progress in a state file and support resume without repeating completed steps.

## Command Entry

```bash
python3 scripts/release_flow.py run \
  --release-version X.Y.Z \
  --next-snapshot A.B.C-SNAPSHOT \
  --highlight-prs PR_ID_1,PR_ID_2 \
  [--state-file .apollo-java-release-state.json] \
  [--confirm-checkpoint CHECKPOINT]
```

### Supported checkpoints

- `PUSH_RELEASE_PR`
- `CREATE_PRERELEASE`
- `TRIGGER_RELEASE_WORKFLOW`
- `CREATE_ANNOUNCEMENT_DISCUSSION`
- `MANAGE_MILESTONES`
- `PUSH_POST_RELEASE_PR`

If execution stops at a checkpoint, rerun with `--confirm-checkpoint <NAME>`.

## Step Mapping (1~7)

1. Bump root `pom.xml` revision from `X.Y.Z-SNAPSHOT` to `X.Y.Z`, create release branch/commit/PR draft.
2. Wait for release PR merge, then create GitHub prerelease (`vX.Y.Z`, target `main`).
3. Trigger `.github/workflows/release.yml`; the workflow publishes through `central-publishing-maven-plugin` with `autoPublish=true` and waits until `published`.
4. Publish announcement discussion in `Announcements` with title/body aligned to existing Apollo Java style.
5. Archive `CHANGES.md`, populate and verify the release milestone, close it, and prepare the next milestone. Open the post-release PR with the next SNAPSHOT and updated milestone link.
6. Promote prerelease tag to official release, mark it as `latest`, after workflow publish succeeds.
7. Report the PR, release, workflow and discussion links, verified milestone PRs, and PRs kept in other milestones.

### Release milestone backfill

- At `MANAGE_MILESTONES`, show the maintainer the PRs to assign, the PRs already in this milestone, and the PRs that will stay in other milestones. Ask for confirmation before writing to GitHub. If the list changes on resume, review the updated preview.
- The script matches commits between the previous and current release tags to PRs merged into `apolloconfig/apollo-java:main`. This includes the release PR and changes such as CI, documentation, and dependency updates. Check any unmatched PRs from the archived `CHANGES.md` before confirming. A missing release PR blocks the operation.
- Confirmation covers creating the release milestone if needed, assigning only unassigned PRs, verifying membership, closing the milestone, and preparing the next one. Keep existing members and other milestone assignments intact. For example, PR #131 merged after `v2.5.0` and belongs to 2.5.0. It stays there and is excluded from the next version's membership check.
- If verification fails, resume with the same state file. Review the refreshed list and confirm the remaining work. Completed assignments are skipped.

## Scripts

- `scripts/release_flow.py`
  - Main orchestrator.
  - Handles preflight, checkpoint gating, workflow execution, resume state, and final summary.
- `scripts/release_notes_builder.py`
  - Uses `CHANGES.md` as primary source.
  - Merges GitHub generated notes for `New Contributors` and changelog link.
  - Builds `Highlights` only from user-selected PRs (`--highlight-prs`) and extracts usage hints from selected PR body/comments/docs changes.
- `.github/workflows/release.yml` (apollo-java repo)
  - Publishes artifacts via Sonatype Central Maven plugin with auto-publish enabled.
- `scripts/github_discussion.py`
  - Creates discussions via GraphQL using category name/slug.
- `scripts/test_release_helpers.py`
  - Unit tests for parser and helper behavior.

## References

- `references/templates.md`: Release note and announcement templates.

## Operational Notes

- Prefer `--dry-run` first to validate plan and checkpoints without side effects.
- Keep release operations on clean working tree unless explicitly bypassing with `--allow-dirty`.
- Do not push, create PRs or releases, trigger workflows, edit milestones, or publish discussions without checkpoint confirmation.
- `--highlight-prs` is required and determines which PRs are used for `Highlights`; do not auto-pick highlights.
- Always show generated release PR/release notes/announcement/post-release PR drafts and confirm wording before corresponding publish checkpoints.
- Release notes `What's Changed` entries should include PR authors using `by @<author> in <PR URL>` format so contributors are notified.
