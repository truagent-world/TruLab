# GitHub Issue #14666: Prevent edits that leave a record's page unable to open

- State: open
- Created: 2026-11-23T15:21:08Z
- Labels: Priority: 1, Theme: Editing, Needs: Breakdown, Needs: Triage, Affects: Data, Needs: Investigation, Lead: @cdrini, Affects: Experience, Needs: Response, Theme: Redirects
- Extracted OLIDs: OL62720972M

### Problem

An edition edit can save values that leave the record's page unable to open. This also sometimes happens with records created by bad imports. When that happens, librarians can't open the page to see or fix the record, and have to revert it through the history or the API.

### Example

[OL62720972M](https://openlibrary.org/books/OL62720972M) was a duplicate edition that a patron tried to clear out themselves, presumably because they couldn't delete it:

- [v1](https://openlibrary.org/books/OL62720972M?v=1): Alma Emprendedora, Del Fondo Editorial, April 25, 2024, ISBN 9786316595140
- [v2](https://openlibrary.org/books/OL62720972M?v=2): ISBN removed
- [v3](https://openlibrary.org/books/OL62720972M?v=3): title, publisher, and publish date each set to `.`

The page wouldn't open while v3 was the current revision. Chrome showed:

```
This page isn't working
openlibrary.org redirected you too many times.
ERR_TOO_MANY_REDIRECTS
```

It opened again after reverting to v1.

### Proposal

Before saving an edit, check that it won't leave the record unable to render, and block the save with a clear message if it would. For example:

- Reject placeholder-only values (such as `.`) in required fields like the title.
- Test-render the record before committing, and refuse the save if rendering fails.
- Apply the same checks to records saved by the importer, so a bad import can't create an unviewable record.

Related: #7899 (general field validation on the book edit form). This issue is narrower: it covers edits that make a record unviewable, not values that are only unrealistic.

### Notes

- I haven't confirmed which value caused the redirect loop. A likely suspect is the title `.`, which the page uses to build the URL slug, so the slug may never match what the redirect expects. Possibly related: #8990 (URLs with a slug and a trailing `/` cause internal errors).
- Records like this are usually patron attempts to "delete" a duplicate, so a clear path to request deletion would also help prevent them.
