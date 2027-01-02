# Flow vs Pinecone: website knowledge base (TASK41808)

Status 20 Dec 2026. On production the Flow base passed 24 of 30 questions and the old Pinecone bot passed 15 of 30 (see "Production run"). The finbyz-dev runs of 16 Dec used a short test base, stand-in embeddings and a free model, so they are not production pass rates.

## Pass rates

| Base | Pages embedded | Questions passed | Measured by |
|---|---|---|---|
| Flow, before the fixes (16.2.8) | 116 of 356 | 4 of 30 | Mukesh, copy of production data, 16 Dec 2026 |
| Flow, after the fixes, short test base | 43 of 43 | 16 of 30 | finbyz-dev, 16 Dec 2026, stand-in embeddings and free model |
| Same, sources labelled by link (8d0767b) | 43 of 43 | 23 of 30 | finbyz-dev, 16 Dec 2026, same setup |
| Flow, after the fixes, full base, production models | 362 added by the sitemap sync | 24 of 30 | Mukesh, production, 20 Dec 2026 |
| Pinecone (old bot, live on the website) | not applicable | 15 of 30 | Mukesh, production, 20 Dec 2026, same judge |

The 4 of 30 was on a partial base (116 of 356 pages) with the old link check (one expected page per question). It does not show how a full base scores.

## Production run

20 Dec 2026, on production, as reported by Mukesh on TASK41808.

- The sitemap sync added 362 pages in 56 s. Embedding all of them took 23 minutes.
- Flow base, production models: 24 of 30 passed (Knowledge Test Run 6dngd5od0b).
- Old website bot (old engine, Pinecone), same 30 questions, same judge: 15 of 30 passed. Among its misses, it gave a wrong founding year (2014), answered a question about cricket, and gave pricing details where it must refuse.
- The 6 Flow failures are missing details: ERPNext not named for AI automation, 2 to 8 weeks, e-way bills, Oracle and Odoo, the FinByzAI description, and the Productify Timesheet.

Flow scores higher than Pinecone. Site config `finbyzai_website_sitemap_url` is set, so the daily job keeps the base in step. Moving the website widget to the Flow base is Mukesh's decision.

## Why embedding was slow

Measured from the code and from the public site on 16 Dec 2026. The production worker log and the embedding call times were not available.

1. The sync job read every page one at a time, in one transaction. Flow queues a page's embedding job only when the source is committed, so nothing was embedded until all 356 pages were read.
2. Flow then read every page a second time (URL source), on the same `long` queue. Production has one long worker (Mukesh's comment), which also runs the sync job.
3. Page reads are slow. 357 pages read 8 at a time took 316 s. The sum of single read times was 2,494 s (7.0 s on average), and the slowest took 38 s. Both our reader and Flow's had a 20 s timeout, so slow pages could fail.
4. Flow embedded each page's menu, header and footer with it.

Steps 1 to 3 alone take most of a 30 minute window, which fits "116 pages in 30 minutes". This is an inference from the code and the read times. The embedding call time of gemini-embedding-001 was not measured.

Fixed in finbyzai (commits 13b6840, 13055e1 and d53aeb1, not pushed):

- Pages are read 6 at a time and committed every 24, so Flow embeds while the rest is read. A failed page is counted and shown on the Knowledge Sitemap; the others stay.
- Each page is a Flow Text source with its title, address, description and text. Flow does not read the page again.
- A page is embedded again only when its text changes, not on every new lastmod.
- The page read timeout is 60 s.
- Each batch of 24 pages is embedded by one job, not one job per page. Measured on finbyz-dev: a page embeds in 0.13 s in a running process, but the first page in a new process takes 7.9 s (2 s to import litellm, 5 s to download its price list). The worker starts a new process for every job, so with one job per page every page paid that 7.9 s. With one job per page, the full sitemap embedded at about 15 pages a minute even though the embedding service answered at once.

Not changed (inside Frappe Flow, proposed only):

- Flow runs one job, and one embedding call, per source. finbyzai now batches its own sitemap pages (above); other Flow sources still use one job each. Loading litellm and its price list once per worker would help every Flow user.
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

## Test run on finbyz-dev

16 Dec 2026, run from Studio (Knowledge, "Run question tests") in Chrome.

What was used:

- Base: 43 pages, the pages that the 30 questions link to (sitemap include patterns), not the full sitemap.
- Embeddings: a local stand-in service that hashes words (512 dimensions). It matches words, not meaning. No embedding model works on finbyz-dev: the free ones have no endpoint, and gemini-embedding-001 has no credits.
- Answer and judge: `nvidia/nemotron-3-ultra-550b-a55b:free` on OpenRouter for both. Production uses other models.

Results:

- Build: all 43 pages read and embedded in 50 s, 734 chunks, none failed.
- Questions: 16 of 30 passed, in 12 min 33 s. A question takes about 24 s (retrieval 2 s, answer 5 s, judge 16 s), one after the other.
- The contact page's 4 chunks hold the page text and its FAQ, with no menu and no footer. info@finbyz.tech is not on it; info@finbyz.com is.

Why the 14 failed (from the judge's reasons):

| Cause | Questions |
|---|---|
| Facts right, no expected link cited | 5, 10, 17, 19, 23, 26 |
| No expected link, and a fact missing | 8, 9, 12, 21, 22, 25 |
| A fact missing | 16, 24 |

- 12 of the 14 cite no link. The answers cite sources as [1], [2]. The judge sees only the answer, not the sources, so it cannot tell which page [1] is. Fixing this (the answer carries the links, or the judge gets the source list) would have passed the 6 in the first row in this run.
- Question 16: the site gives two answers. The ERPNext implementation service page says three to five months for a mid-size company; the ERP myths article says 2 to 8 weeks. The test expects the article. [[NEEDS: Mukesh to say which one is right]]
- Question 25: the contact page has two phone numbers; the answer gave one, the test wants both.
- Question 24: the right page (ERPNext time tracking) says Windows, but the answer did not.

Second run, after commit 8d0767b (each source in the prompt is labelled "Source: <link>", not "[1]"): 23 of 30 passed, in 9 min 45 s. Questions 5, 8, 9, 10, 17, 19 and 26 now pass; no question that passed before failed. Still failing:

| Cause | Questions |
|---|---|
| The site gives two answers (see question 16 above) | 16 |
| One of two phone numbers | 25 |
| "Windows and macOS" left out | 24 |
| A fact left out | 12, 21, 22, 23 |

Questions 12 and 21 still cite no link. The same free model answers and judges; one run per setup, so a question or two may change from run to run.

These dev runs did not measure the full sitemap, real embeddings (gemini-embedding-001), the production models or the Pinecone bot. See "Production run" for those.
