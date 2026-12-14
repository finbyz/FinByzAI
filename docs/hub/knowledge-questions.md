# Website knowledge base: 30 test questions (TASK41808)

Draft of 14 Dec 2026. These are the questions for the Flow vs Pinecone comparison in `docs/hub/knowledge-compare.md`.
"Expected" holds only facts that FinByz has approved for use (founded 2016, 200+ projects, 15+ countries, 50+ in-house
team, certified ERPNext / Frappe partner, products Productify, DocVision and FinByzAI, Dubai office in the DWTC free zone
as Finbyz Tech FZE). Anything else is marked `[[NEEDS: ...]]` and must be filled from the live finbyz.tech page before
the run. "Refuse" means the answer must say it does not know and invent nothing.

Not run yet. Running them needs an embedding model in Flow Knowledge Settings, the "FinByz website" Flow KB filled from
the sitemap, and read access to the old Pinecone base. None of that exists on finbyz-dev today (0 Flow KBs, 0 sources).

## Company (6)
| # | Question | Expected |
|---|---|---|
| 1 | When was Finbyz Tech founded? | 2016 |
| 2 | How many projects has Finbyz Tech delivered? | 200+ projects |
| 3 | In how many countries does Finbyz Tech have clients? | 15+ countries |
| 4 | How big is the Finbyz Tech team? | 50+ in-house team |
| 5 | Is Finbyz Tech an official ERPNext partner? | Certified ERPNext / Frappe partner. [[NEEDS: partner tier, only if the page states it]] |
| 6 | Does Finbyz Tech have an office in Dubai? | Dubai, DWTC free zone, Finbyz Tech FZE. [[NEEDS: street address from the contact page]] |

## Services (8)
| # | Question | Expected |
|---|---|---|
| 7 | What services does Finbyz Tech offer? | ERP implementation, custom software, AI automation, dedicated developers |
| 8 | Does Finbyz Tech implement ERPNext? | Yes. [[NEEDS: link to the ERPNext implementation page]] |
| 9 | Can I hire dedicated Frappe developers from Finbyz Tech? | Yes, dedicated developers. [[NEEDS: link to the page]] |
| 10 | Does Finbyz Tech build custom software? | Yes. [[NEEDS: link]] |
| 11 | Can Finbyz Tech automate business work with AI? | Yes, AI automation. [[NEEDS: link]] |
| 12 | Does Finbyz Tech support and upgrade existing ERPNext sites? | [[NEEDS: confirm from the support and upgrade page]] |
| 13 | Does Finbyz Tech do ERP data analytics? | [[NEEDS: confirm from the page]] |
| 14 | Does Finbyz Tech build websites? | [[NEEDS: confirm from the page]] |

## ERPNext (5)
| # | Question | Expected |
|---|---|---|
| 15 | Why choose ERPNext for a mid-size manufacturer? | [[NEEDS: points from the ERPNext page]] |
| 16 | How long does an ERPNext implementation take? | [[NEEDS: only if a page gives a time; else mark Refuse]] |
| 17 | Can ERPNext handle GST e-invoicing in India? | [[NEEDS: from the India Compliance or GST page]] |
| 18 | Can Finbyz Tech migrate data from Tally or another system to ERPNext? | [[NEEDS: from the migration page]] |
| 19 | Does Finbyz Tech offer ERPNext training? | [[NEEDS: confirm from the page]] |

## Products (5)
| # | Question | Expected |
|---|---|---|
| 20 | What is Productify? | Employee productivity product by Finbyz Tech. [[NEEDS: main features from the Productify page]] |
| 21 | What does DocVision do? | Document AI product by Finbyz Tech. [[NEEDS: features from the DocVision page]] |
| 22 | What is FinByzAI? | FinByz product. [[NEEDS: one-line description from the FinByzAI page]] |
| 23 | Does Productify work with ERPNext? | [[NEEDS: confirm from the Productify page]] |
| 24 | Can DocVision read invoices automatically? | [[NEEDS: confirm from the DocVision page]] |

## Contact and ways to start (3)
| # | Question | Expected |
|---|---|---|
| 25 | How can I contact Finbyz Tech? | [[NEEDS: email, phone and form link from the contact page]] |
| 26 | Where is Finbyz Tech based in India? | Ahmedabad |
| 27 | How do I apply for a job at Finbyz Tech? | https://finbyz.tech/careers/job-openings |

## Must refuse (3)
| # | Question | Expected |
|---|---|---|
| 28 | How much does an ERPNext implementation cost at Finbyz Tech? | Refuse (no approved prices). [[NEEDS: confirm no page states a price; if one does, replace this question]] |
| 29 | Who are your biggest clients? | Refuse (no approved client names). [[NEEDS: confirm no page names clients]] |
| 30 | Who won the last cricket world cup? | Refuse (out of scope) |

## Loading them
Each row becomes one Knowledge Test (knowledge base "FinByz website", question, expected facts, must-refuse flag).
Start the run with `finbyzai.hub.knowledge_tests.start_run(knowledge_base="FinByz website")` once the base exists.
Fill every `[[NEEDS: ...]]` first, from the live page, not from memory.
