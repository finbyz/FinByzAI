# AI Agent inventory (erp.finbyz.tech, 14 Dec 2026)

38 AI Agents. "AI Function" = already routed by the AgentService shim to a hub AI Function (one-shot, Flow Model keys).
"Old engine" = still runs on the LangChain agent code and must move to Flow (TASK41809). KB = knowledge base used.

## Already on AI Functions (24)
AI Resume Ranker, Client Report Mailer Agent, Code Snippet Content Writer Agent, Code Snippet Page Generator Agent,
Code Snippet To NextJs Page Agent, Company Research, Content Research Agent, Content Revision Agent, Email Builder
Generator, Email Builder Row Copilot, FAQ Reviser Agent, Interview Summary Agent, Lead Follow up, Meeting MOM Generation
Agent, Meeting Task Planner Agent, NextJs Blog Post Generator Agent, NextJS Webpage Generator Agent, Page Placement
Agent, Social Media Post Generator, Workflow Builder Editor, Workflow Builder Generator, YouTube Trends Analysis Agent,
YouTube Video Idea Generator Agent, YouTube Video Post Generator Agent.
All 24 passed a live call on 14 Dec 2026 (test copy) and the 8 used in the last 10 days passed on production.

## Still on the old engine (16): move to Flow agents in the owning app
| Agent | Type | Model | KB | Tools | Owner app (proposed) |
|---|---|---|---|---|---|
| Finbyz Bot - AI Agent (website chatbot) | ReAct | claude-haiku-5-5 | finbyz_tech_knowledge_base | Create CRM Lead | chatforge / finbyzweb |
| Chat Agent | ReAct | claude-sonnet-5-5 | finbyz_tech_knowledge_base | Get Youtube Video Transcription | finbyzai |
| Content Writer | (none) | claude-sonnet-5-5 | finbyz_tech_ai_knowledge_base | Extract main content from url | content engine |
| FAQ Generator | ReAct | claude-haiku-5-5 | finbyz_marketing_retriver | Extract main content from url | content engine |
| SEO Generator | (none) | claude-haiku-5-5 | finbyz_marketing_retriver | Extract main content from url | content engine |
| Related Links Finder Agent | ReAct | claude-haiku-5-5 | finbyz_tech_knowledge_base | Extract main content from url | content engine |
| LinkedIn Content Agent | Chain | claude-sonnet-5-5 | finbyz_tech_knowledge_base | - | content engine |
| FAQs Agent | ReAct | claude-haiku-5-5 | - | Extract main content from url | content engine |
| Schema Builder v1 | ReAct | claude-sonnet-5-5 | - | Extract main content from url | content engine |
| Page Promotion Agent | (none) | claude-sonnet-5-5 | - | - | content engine |
| Person Research | ReAct | claude-sonnet-5-5 | - | Extract main content from url | ai_crm (has an old get_text error) |
| Chatbot Prompt Generator | ReAct | claude-sonnet-5-5 | - | Extract content from url | chatforge |
| Business Card Extractor | ReAct | claude-haiku-5-5 | - | - | ai_crm |
| Email Builder Copilot | Chain | claude-sonnet-5-5 | - | Generate Email Image | finbyzreach (mail engine) |
| Job Skills Extractor | Chain | claude-haiku-5-5 | - | - | hrms side (finbyz) |
| Social Media Image Generation Agent | Image | openrouter/google/gemini-3.1-flash-image | - | - | content engine (AI Function "image") |

"Extract main content from url" maps to Flow's built-in web_fetch. Create CRM Lead, Generate Email Image and
Get Youtube Video Transcription need `@tool` functions in their owner apps.
(16 rows: Job Skills Extractor and Social Media Image Generation Agent have no AI Function link either.)
