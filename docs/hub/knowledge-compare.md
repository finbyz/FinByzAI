# Flow vs Pinecone: website knowledge base (TASK41808)

Status 16 Dec 2026. No pass rate after the fixes exists yet: no model or embedding call works on finbyz-dev, and the old Pinecone bot was not run. This page states what was measured, where, and what still needs a live run.

## Pass rates

| Base | Pages embedded | Questions passed | Measured by |
|---|---|---|---|
| Flow, before the fixes (16.2.8) | 116 of 356 | 4 of 30 | Mukesh, copy of production data, 16 Dec 2026 |
| Flow, after the fixes | [[NEEDS: live run]] | [[NEEDS: live run]] | not run |
| Pinecone (old bot) | not applicable | [[NEEDS: live run]] | not run |

The 4 of 30 was on a partial base (116 of 356 pages) with the old link check (one expected page per question). It does not show how a full base scores.

## Why embedding was slow

Measured from the code and from the public site on 16 Dec 2026. The production worker log and the embedding call times were not available.

1. The sync job read every page one at a time, in one transaction. Flow queues a page's embedding job only when the source is committed, so nothing was embedded until all 356 pages were read.
2. Flow then read every page a second time (URL source), on the same `long` queue. Production has one long worker (Mukesh's comment), which also runs the sync job.
3. Page reads are slow. 357 pages read 8 at a time took 316 s. The sum of single read times was 2,494 s (7.0 s on average), and the slowest took 38 s. Both our reader and Flow's had a 20 s timeout, so slow pages could fail.
4. Flow embedded each page's menu, header and footer with it.

Steps 1 to 3 alone take most of a 30 minute window, which fits "116 pages in 30 minutes". This is an inference from the code and the read times. The embedding call time of gemini-embedding-001 was not measured.

Fixed in finbyzai (commits 13b6840 and 13055e1, not pushed):

- Pages are read 6 at a time and committed every 24, so Flow embeds while the rest is read. A failed page is counted and shown on the Knowledge Sitemap; the others stay.
- Each page is a Flow Text source with its title, address, description and text. Flow does not read the page again.
- A page is embedded again only when its text changes, not on every new lastmod.
- The page read timeout is 60 s.

Not changed (inside Frappe Flow, proposed only):

- Flow runs one job, and one embedding call, per source. A batch job that embeds several sources in one call would cut the number of calls.
- Flow's URL source keeps menus and footers, and has a 20 s timeout. Page text without `nav`, `header` and `footer` would help every Flow user.

## Why answers cited other pages

Measured on all 357 sitemap pages, with Flow's own HTML extraction ("before") and the new page text ("after").

| | Before | After |
|---|---|---|
| Characters | 5,291,195 | 4,780,676 |
| Chunks (1,000 characters, 200 overlap) | 6,736 | 6,088 |
| Pages that contain "Finbyz Tech FZE" | 357 | 203 |
| Pages that contain "custom software" | 357 | 19 |
| Pages that contain "AI automation" | 357 | 72 |
| Pages that contain info@finbyz.tech | 357 | 4 |

The footer carried "Since 2016", the Dubai FZE line, the service list and info@finbyz.tech on every page, so for company questions the top hits were footer chunks of unrelated pages.

The test also asked for one page where many pages are right. "2016" is on 336 pages, "15+ countries" on 311, "200+ projects" on 189, "50+ in-house team" on 37. Each question now accepts every page that states all its facts (see knowledge-questions.md).

Retrieval settings (8 passages, hybrid search, 1,000 character chunks) and the strict prompt are not changed. Nothing measured shows they are the problem; change them only if the live run shows misses with the right page in the base.

## To do on a copy of production data

1. Deploy finbyzai with these commits and migrate. The patch `update_knowledge_questions` updates the 30 questions.
2. Run `finbyzai.hub.sitemap.sync_sitemap` for the website sitemap. Old URL sources are replaced by Text sources once, so every page is embedded again.
3. Record: time until all Flow Knowledge Sources are Completed, and how many Failed.
4. Run the 30 questions (Knowledge Test Run on "FinByz website") and the same 30 on the Pinecone bot. Fill in the table above.
5. If Flow scores lower than Pinecone, stop and report before turning chatforge/finbyz_bot back on.
