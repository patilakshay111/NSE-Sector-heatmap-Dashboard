# Security Policy

## Secrets

This project runs on secrets (Upstox token, AI keys, Redis credentials).
Rules:

- **Never commit `.env`, tokens, or keys.** `.env` and `data/` are
  gitignored and CI blocks committed secrets. All deploys read secrets
  from the Render service environment, never from the repo.
- Rotate any credential the moment you suspect it leaked (Upstox tokens
  can be regenerated; AI keys can be revoked at their consoles).

## Reporting a vulnerability

Open a GitHub issue titled `[security]` describing the issue and how to
reproduce it. Do not include live secrets in the report. Expect a first
response within a few days; fixes ship as patch tags.

## Scope notes

- The paper-trading engine is a simulator: it cannot move real money by
  design (no order-execution code exists in this repo).
- Market data is educational commentary, not investment advice.
