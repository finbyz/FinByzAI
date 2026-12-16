# AI Agent inventory (erp.finbyz.tech, 14 Dec 2026)

38 AI Agents. "AI Function" = already routed by the AgentService shim to a hub AI Function (one-shot, Flow Model keys).
"Old engine" = still runs on the LangChain agent code and must move to Flow (TASK41809). KB = knowledge base used.

## Status 16 Dec 2026

From Mukesh's comments on TASK41809 and the code on `version-16`:

- On a copy of production data, all 26 agents linked to AI Functions ran with a live model.
- Chat Agent, Person Research and Related Links Finder Agent are declared as Flow agents but still run on the old
  engine: no run-as user is set. They get a live run, `flow_run_as` and a relink once the website base is full
  (TASK41808).
- Finbyz Bot (`chatforge/finbyz_bot`) is disabled on production until the website base passes its questions.
- Flow tools, synced as Flow Tools on migrate: `chatforge/create_crm_lead`, `chatforge/create_chatbot_lead`,
  `ai_crm/generate_email_image`, `ai_crm/get_youtube_video_transcription`, and the Productify tools in productivity_next:
  `whoami`, `team_activity`, `work_time`, `task_status`, `project_status` (bf0c993). The Productify tools were checked
  on finbyz-dev only, with no live agent run.
- The email builder makes images through the hub function `email_image`, not the old LangChain tool
  (finbyzreach c3f9f7a, not pushed).
- `AgentService` loads LangChain only for an agent that is not linked; the first use per agent is written to the
  `finbyzai.legacy_agents` log (finbyzai 5ce646c). The workflow builder and the hub no longer load LangChain when
  imported.

The 14 Dec inventory below is kept for the record.

## Already on AI Functions (24)
AI Resume Ranker, Client Report Mailer Agent, Code Snippet Content Writer Agent, Code Snippet Page Generator Agent,
Code Snippet To NextJs Page Agent, Company Research, Content Research Agent, Content Revision Agent, Email Builder
Generator, Email Builder Row Copilot, FAQ Reviser Agent, Interview Summary Agent, Lead Follow up, Meeting MOM Generation
Agent, Meeting Task Planner Agent, NextJs Blog Post Generator Agent, NextJS Webpage Generator Agent, Page Placement
Agent, Social Media Post Generator, Workflow Builder Editor, Workflow Builder Generator, YouTube Trends Analysis Agent,
YouTube Video Idea Generator Agent, YouTube Video Post Generator Agent.
All 24 passed a live call on 14 Dec 2026 (test copy) and the 8 used in the last 10 days passed on production.

## Where the other 14 go (status 14 Dec 2026, nothing run on production)
"Declared" = code committed on a local branch, not pushed, not run against a live model.
"On migrate" = the AI Agent converter does it when the site has the Flow knowledge base it needs
(`finbyzai/hub/agent_conversion.py`: `KNOWLEDGE_BASE_MAP`, `URL_TOOLS`). Expected, not tested on production.

| Agent | Goes to | State |
|---|---|---|
| Finbyz Bot - AI Agent | Flow agent `chatforge/finbyz_bot`, public, "FinByz website" KB, `create_crm_lead` | Declared (chatforge `hub/5-flow-tools`, 4e02ce9). Not linked: it moves with the widget and API (`chatforge-migration.md`). |
| Chat Agent | Flow agent `ai_crm/chat_agent` | Declared (ai_crm, 529c6b1). The old agent had no instructions, the text is new. Linked on migrate. |
| Person Research | Flow agent `ai_crm/person_research`, web search and fetch, no confirmation card | Declared (ai_crm, 529c6b1). Linked on migrate. |
| Related Links Finder Agent | Flow agent `finbyzweb/related_links_finder`, "FinByz website" KB | Declared (finbyzweb `hub/5-flow-tools`, 3e48fa2). Linked on migrate. |
| Content Writer, FAQ Generator, SEO Generator, Schema Builder v1, Chatbot Prompt Generator, LinkedIn Content Agent, Page Promotion Agent | AI Function, grounded on a Flow KB where the old agent had one, page read first where it had the URL tool | On migrate (finbyzai eb283fe, af7fd61). FAQ Generator becomes `faq_generator_with_knowledge`. Needs the three Flow KBs first (TASK41808). |
| Job Skills Extractor | Hub function `job_skills_extractor` | Linked on migrate (fcbe0f3). |
| FAQs Agent | Hub function `faq_generator` | Linked on migrate (fcbe0f3). |
| Email Builder Copilot | AI Function `email_builder_copilot` (same as its Generator and Row Copilot) | On migrate. Its Generate Email Image tool was only named in the prompt: finbyzreach makes images from `src: "generate: ..."` after the reply. The two hint strings in finbyzreach `email_template_builder/ai.py` that named the tool now say `src: "generate: ..."` (finbyzreach cddd7a6, syntax-checked only). |
| Business Card Extractor | AI Function `business_card_extractor` | On migrate. AI Functions now send an `image_url` input (https or data:image URL) as an image. The old agent also took base64 and file-id forms; no caller was found in ai_crm, finbyzreach or finbyz, so check who calls it. |
| Social Media Image Generation Agent | Image AI Function `social_media_image`, declared by ai_crm (ed6f2d4) | Not linked: no caller was found, and the shim would return a different shape than the old image path. Link it once its callers are checked. |

Which KB maps where (proposed in TASK41808, please check): `finbyz_tech_knowledge_base` to "FinByz website",
`finbyz_marketing_retriver` to "FinByz marketing and sales", `finbyz_tech_ai_knowledge_base` to "FinByz products and AI".

Rules the converter follows: a URL-tool agent converts only with 3 steps or fewer, so researchers (Related Links Finder at
12, Person Research at 25) stay Flow agents. A function may name only a handler from the hub or an engine app's
`finbyzai_functions` hook as `prepare_inputs`; page reads stay on the finbyz.tech hosts.

"Extract main content from url" maps to Flow's built-in web_fetch. Create CRM Lead, Generate Email Image and
Get Youtube Video Transcription are `@tool` functions in chatforge and ai_crm (merged and deployed by 16 Dec).

Not verified: no converted agent or function was run with a live model in this round, and the dry run on finbyz-dev
(older than production) did not match production's agent settings.
