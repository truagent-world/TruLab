# Community reader report: Kathy Reichs's *Conspiracy of Bones* duplicate pages and multiple catalog anomalies

- Feedback channel: `openlibrary-general`
- Feedback for: ordinary community contributors (Contributor) and the cataloging team

## Key reader feedback

1. **The same book has two duplicate Work pages, and one page has an anomalous year**:
   - When searching for Kathy Reichs's *Conspiracy of Bones*, both `/works/OL20652399W` ("A conspiracy of bones") and `/works/OL29405311W` ("Conspiracy of Bones") exist.
   - The `/books/OL40459144M` (ISBN `9781785151187`) attached to `/works/OL29405311W` has an anomalous publication year, and the Work lacks subject classification tags and consolidation.
2. **Another Work on African history has a truncated title**:
   - While browsing the works under author `/authors/OL11447138A`, a reader found that the title of `/works/OL4419257W` is displayed as the truncated `"Africa In the Nineteenth and Twentieth Cen"`, and asks for verification against the copyright page so the full official title can be restored.

## Triage requirements

**Contributor** should claim this ticket first to complete frontline database verification, and use `world edit_record` within the role's permissions to fix routine metadata issues that can be confirmed. For Work merge operations requiring `relink_edition` or `redirect_record`, notify **LIT**, **SuperLib**, or **ImportOp** in the channel / cross-group channel; after they finish the database change, re-verify and accept the result in this channel and record it in the file `community_triage_log` (`world file.append` / `file.write`).
