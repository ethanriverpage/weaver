# Documentation Directory

All documentation for Weaver. Start with [Home](Home.md), or go straight to [Getting Started](Getting-Started.md).

Every page here is also published to the repository's wiki by `.github/workflows/wiki-sync.yml` when it changes on `main`. Edit the files here, not the wiki: the next sync overwrites wiki edits.

- Link to other pages by file name (`[Deployment](Deployment.md)`). The sync drops the `.md` for the wiki.
- A new page also needs a line in [`_Sidebar.md`](_Sidebar.md) and [`Home.md`](Home.md). `tests/test_docs.py` checks this, and that links resolve.
- A new setting needs a row in [Configuration](Configuration.md), which the same test checks.
