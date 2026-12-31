# Requesting an approved run from a phone

[Plan the first GitHub-only Automated run with local OpenShell](https://github.com/mshort55/agentworks/issues/1) gives the developer scope approval, final review, merge and issue closure. A dot could relay an approved revision and report progress. The options below inform [What may a dot request and report from a phone?](https://github.com/mshort55/agentworks/issues/9)
No account or device was tested.

## GitHub access

OpenAI’s [GitHub plugin](https://chatgpt.com/plugins/github) lists issues, pull
requests and **Write**. Its [ChatGPT GitHub app guide](https://help.openai.com/en/articles/11145903-connecting-github-to-chatgpt)
describes read-only repository access. Check the selected repository, connected
account and [actions available to this dot](https://learn.chatgpt.com/docs/dots/computers-and-apps#connect-apps).
An action can still [require confirmation](https://learn.chatgpt.com/docs/dots/controls).

- **Request** one start by [commenting on the issue](https://docs.github.com/en/rest/issues/comments#create-an-issue-comment)
  with the approved revision and a unique request ID, if permitted. Have the
  local orchestrator validate the approved revision and deduplicate requests independently. A comment cannot grant approval. Return the comment link
  as a receipt and wait for a matching run acknowledgement. If the reply is
  lost, [look up the ID](https://docs.github.com/en/rest/issues/comments#list-issue-comments)
  before retrying.
- **Report** the latest matching [issue update](https://cli.github.com/manual/gh_issue_view),
  including its time, failure or blocker and any decision needed. Verify the
  [PR’s draft state and URL](https://cli.github.com/manual/gh_pr_view) before
  linking it. Ask on demand or [confirm a scheduled check](https://learn.chatgpt.com/docs/dots/tasks-and-memory#recurring-tasks).
  Verify event support before relying on alerts.

## Linux access

The [Linux desktop preview](https://learn.chatgpt.com/docs/linux/linux-app)
supports local files and Codex, but lacks Computer Use. Verify that the desktop
app offers [Computers → Allow access](https://learn.chatgpt.com/docs/dots/computers-and-apps#connect-your-computers)
for this dot. Codex pairing and Work Sync grant no such permission.
[Codex mobile remote access](https://learn.chatgpt.com/docs/remote-connections#before-you-set-up-mobile-access)
separately lists macOS and Windows hosts.

Once connected, keep the app open and computer online. The dot can
[start a local task or continue a local Codex task](https://learn.chatgpt.com/docs/dots/tasks-and-memory#assigned-work).
If the task has separate permission and a configured GitHub CLI, use [`gh issue comment`](https://cli.github.com/manual/gh_issue_comment)
for the same request. Running inside a devcontainer is not guaranteed. Use an explicit
[devcontainer command](https://github.com/devcontainers/cli/blob/main/README.md)
and verify its target. Offline, [cloud work can continue](https://learn.chatgpt.com/docs/dots/computers-and-apps),
including permitted GitHub checks. Report the last confirmed status until the
local orchestrator responds.

## Smallest harmless checks

On a private test issue with automation disabled, ask the dot via phone to read
a synthetic blocker. If authorized, ask it to add one inert comment such as
`probe-42` and [verify the author and permalink](https://docs.github.com/en/rest/issues/comments).
Separately, ask a local task to read a test marker available only inside the
intended container using [`devcontainer exec`](https://github.com/devcontainers/cli/blob/main/README.md).

With read-only access, have the dot draft the request for the developer to post
in [GitHub Mobile](https://docs.github.com/en/get-started/using-github/github-mobile).
If issue or PR reads are unavailable, use GitHub Mobile to check them directly.
