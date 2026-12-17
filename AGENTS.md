# Freefall development

## Before starting each new feature

Sync the fork with upstream before editing code or creating a feature branch.

1. Check `git status --short --branch` and `git remote -v`. Identify the remotes by URL. In this checkout `origin` points to `walidboulanouar/freefall` (upstream) and `fyr91` points to `fyr91/private-freefall` (the fork). A fresh clone may use different names.
2. Fetch the latest `main` from both repositories. Start from the fork's current `main`. With a clean local `main`, run `git pull --ff-only fyr91 main` using the verified fork remote. If the checkout has unrelated edits or unpublished commits, preserve them and use a clean worktree based on the fetched fork branch.
3. Check whether upstream `main` is already an ancestor of the fork's `main`. If upstream has new commits, merge them into the fork base with `git merge --no-edit origin/main` using the verified upstream remote. Preserve fork features such as MiMo TTS. Resolve conflicts and run the affected tests before pushing.
4. Review the outgoing commits and run the credential checks below. Push the synced base to the fork only with `git push fyr91 HEAD:main` when it has changed. If the remote advanced, fetch and integrate the new commits before retrying. Never force-push or discard fork commits to sync.
5. Verify the fork's remote `main` contains both the previous fork tip and the fetched upstream tip. Start the new feature from that synced commit. Report any unresolved sync blocker before proceeding.

## Public repository credentials

Treat `fyr91/private-freefall` as public. Keep real credentials in the macOS Keychain or ignored local configuration. Use placeholders in examples and tests.

Before every commit and push, review staged files and the full outgoing commit range, including intermediate commits, for API keys, tokens, local configuration, logs and private data. Keep secret values out of tool output. If any credential is present, stop the push and remove it from all unpublished commits before continuing.
