---
name: my-plan-implement
version: 1.0.0
description: |
  Implement a written plan end to end: claim the ticket, build the change in a
  worktree per affected repository, run tests, and open a merge request. Use
  when the user invokes /my-plan-implement with a plan path, @-file, or URL.
compatibility: claude-code cursor codex gemini-cli opencode
argument-hint: <plan>
arguments: [plan]
---

# Implement Plan

Plan: $plan

1. If there is a ticket associated with this plan, assign the ticket to me and set its status to In Development. Use /anthropic-skills:jira-mcp.
2. Using a worktree for each affected repository's latest `origin/main`, implement this plan.
3. When running tests, use the existing postgres instance running in docker. This will not cause any issues or conflicts.
4. When finished, create a merge request by following /my-merge-request. Ensure the ticket ID is represented in the MR title.
