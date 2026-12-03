# 0001: Drive the installed Claude Code CLI for subscription use

Status: accepted, 2026-12-01

## Context

Foreman should be able to use a Claude Pro subscription. Anthropic's [legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance) permits an end user to sign in to the unmodified Claude Code binary, and says developers building products, including with the Agent SDK, should use API keys. A person's own Claude Code settings may route it elsewhere, for example to a local proxy.

## Decision

Run the installed `claude` binary as a subprocess, with a scrubbed environment and without user settings. Do not use the Agent SDK for the subscription path. Do not touch credentials or edit the user's settings. Run one Claude session at a time by default.

## Consequences

- Permission handling goes through CLI mechanisms; see [0006](0006-claude-code-permissions.md).
- The tool is personal and single-user. Distributing it needs a different authentication design.
- Terms can change; an API key backend remains an option.
