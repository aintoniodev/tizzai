# AGENTS.md

Tizzai is a voice tutor that draws on a shared whiteboard while it explains. The spec and its tickets are issues in this repo. A change in behaviour changes the spec first.

Use the vocabulary in `GLOSSARY.md`, and respect the ADRs in `docs/adr/`.

Never commit secrets or private lessons. API keys live in `.env`, which is gitignored. Private lessons live outside the repository (ADR-0004).

## Agent skills

### Issue tracker

Issues and specs live in this repo's GitHub Issues. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default triage labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human` and `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the root. See `docs/agents/domain.md`.
