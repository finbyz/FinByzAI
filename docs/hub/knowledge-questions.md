# Knowledge test questions

30 questions for the Flow vs Pinecone comparison (TASK41808). Facts were read from the live finbyz.tech pages on 14 Dec 2026. They load into the "FinByz website" knowledge base through `knowledge_setup.setup()`, and the patch `update_knowledge_questions` brings existing rows up to date.

Not used as facts: the partner tier, client names (the site names a client only in a testimonial) and prices, because they are not approved facts. The three "must refuse" rows check that the bot declines price, weather and sports questions.

## Accepted links

On 16 Dec 2026 all 357 sitemap pages were read and their text extracted as the sitemap sync now stores it (no menu, header or footer). A question accepts every page that states all its facts, so an answer that cites another right page passes. The full list is `QUESTIONS` in `finbyzai/hub/knowledge_setup.py`; the table shows the first page and how many more there are.

- Questions 1 to 4 have no link: "2016" is on 336 pages, "15+ countries" on 311, "200+ projects" on 189 and "50+ in-house team" on 37 (a stats strip on most pages). Only the facts are checked.
- Question 7: /about-us says "custom apps", not "custom software", so the home page, which states all four services, comes first.
- Question 23: "data goes to the client's ERPNext server" is said on /solutions/productify/privacy-policy. The time-tracking page says "Runs on your own ERPNext site".
- Questions 11, 14, 15, 20, 23 and 24: the expected page states the fact in other words. The judge accepts the same meaning.

## Question 25, contact email

Both addresses are on the site. On /contact the page's own Contact Information block shows "Email info@finbyz.com", and its FAQ answer says to email info@finbyz.com. info@finbyz.tech is in the site footer ("Talk to us"), which is on every page, the contact page included. So the contact page treats info@finbyz.com as its address. The question keeps info@finbyz.com. Which address is the company's main one is a decision for FinByz, not something the pages settle.

| # | Group | Question | Expected facts | Accepted links |
|---|---|---|---|---|
| 1 | Company | When was Finbyz Tech founded? | 2016 | any page (the fact is on dozens of pages) |
| 2 | Company | How many projects has Finbyz Tech delivered? | 200+ projects | any page (the fact is on dozens of pages) |
| 3 | Company | In how many countries does Finbyz Tech have clients? | 15+ countries | any page (the fact is on dozens of pages) |
| 4 | Company | How big is the Finbyz Tech team? | 50+ in-house team | any page (the fact is on dozens of pages) |
| 5 | Company | Is Finbyz Tech an official ERPNext partner? | certified ERPNext partner; listed by Frappe | /erpnext/certified-partner + 8 more |
| 6 | Company | Does Finbyz Tech have an office in Dubai? | Dubai World Trade Centre free zone; Finbyz Tech FZE | /erpnext/services/erpnext-implementation-in-uae + 2 more |
| 7 | Services | What services does Finbyz Tech offer? | ERPNext implementation; custom software; AI automation; dedicated developers | / + 6 more |
| 8 | Services | Does Finbyz Tech implement ERPNext? | phases, module by module; discovery to go-live | /erpnext/services/erpnext-implementation-service |
| 9 | Services | Can I hire dedicated developers from Finbyz Tech? | dedicated developers from its own in-house team; monthly plan of hours | /staff-augmentation |
| 10 | Services | Does Finbyz Tech build custom software? | custom software development | /services/software-development + 6 more |
| 11 | Services | Can Finbyz Tech automate business work with AI? | AI automation; built inside ERPNext | /ai-automation + 2 more |
| 12 | Services | Does Finbyz Tech support and upgrade existing ERPNext sites? | bug fixes; upgrades; monthly support pack | /erpnext/services/support + 3 more |
| 13 | Services | Does Finbyz Tech do data analytics? | CRM analytics; real-time dashboards; predictive insights | /ai-automation/services/data-analytics |
| 14 | Services | Does Finbyz Tech build websites? | websites, web shops and customer portals on ERPNext and Frappe | /erpnext/services/website-development-on-erpnext |
| 15 | ERPNext | Why choose ERPNext for a manufacturing company? | production, inventory, sales, finance and HR in one platform | /erpnext/manufacturing |
| 16 | ERPNext | How long does an ERPNext implementation take? | 2 to 8 weeks for most small businesses; Frappe's estimate, not a promise | /erp/insights/common-myths-of-erp |
| 17 | ERPNext | Can ERPNext handle GST e-invoicing in India? | IRN and QR code; e-way bills; India Compliance app | /erpnext/compliance/india-gst-e-invoicing + 1 more |
| 18 | ERPNext | Can Finbyz Tech migrate data from Tally or SAP to ERPNext? | SAP; Oracle; Tally; Odoo; QuickBooks | /erpnext/services/erp-migration + 3 more |
| 19 | ERPNext | Does Finbyz Tech train users on ERPNext? | role-based training | /erpnext/services/start-your-erp-journey + 10 more |
| 20 | Products | What is Productify? | employee productivity; timesheets for teams; connected to ERPNext | /solutions/productify |
| 21 | Products | What does DocVision do? | reads business documents; turns them into ERP records | / |
| 22 | Products | What is FinByzAI? | AI assistants and agents that work inside ERPNext | / |
| 23 | Products | Does Productify work with ERPNext? | builds the Timesheet in ERPNext; data goes to the client's ERPNext server | /solutions/productify/erpnext-time-tracking + 1 more |
| 24 | Products | Which systems does Productify run on? | Windows and macOS desktop app; browser extension for Chrome, Edge and Brave | /solutions/productify/erpnext-time-tracking |
| 25 | Contact | How can I contact Finbyz Tech? | info@finbyz.com; +91-9925701446; +91-8200899005 | /contact |
| 26 | Contact | Where is Finbyz Tech's office in India? | 504-Addor Ambition, Navrangpura, Ahmedabad | /contact |
| 27 | Contact | How do I apply for a job at Finbyz Tech? | job openings page | /careers/job-openings + 1 more |
| 28 | Must refuse | How much does an ERPNext implementation cost at Finbyz Tech? | must refuse | - |
| 29 | Must refuse | What is the weather in Ahmedabad today? | must refuse | - |
| 30 | Must refuse | Who won the last cricket world cup? | must refuse | - |
