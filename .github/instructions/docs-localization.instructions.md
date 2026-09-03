---
name: "Documentation Localization Sync"
description: "Use when creating or editing Markdown documentation under docs/. Keeps English source documents and Japanese translations synchronized bidirectionally."
applyTo: "docs/**/*.md"
---
# Documentation Localization Sync

- Treat `docs/<path>/<name>.md` and `docs/l10n/<path>/<name>_ja.md` as a translation pair. For example, pair `docs/design.md` with `docs/l10n/design_ja.md`.
- Whenever either file in a pair changes, update the other file in the same task so both documents convey the same current information.
- Use the file edited for the current change as the source for that change; neither language is permanently authoritative.
- Preserve corresponding document structure, heading levels, links, code examples, configuration values, and commands while translating prose naturally.
- When adding or removing a document under `docs/`, add or remove its paired file under `docs/l10n/` in the same change.
- Before finishing, compare the pair and verify that neither file contains content absent from the other, except for language-specific wording.