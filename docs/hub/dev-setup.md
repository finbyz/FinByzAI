# FinByzAI hub: developer set-up

How to work on the hub without touching erp.finbyz.tech. Written 14 Dec 2026 from the way 16.2.0 to 16.2.5 were tested
and deployed.

## Needs
- Frappe 16.60 or newer (Flow is in core). `flow_bridge.flow_version_ok()` refuses older versions.
- ERPNext, HRMS and the FinByz apps that FinByzAI's workflow steps call (finbyzreach, finbyz). The optional
  integrations (asana_integration, aircall_integration, customer_portal) are not installed on our production bench;
  their tests fail there with ModuleNotFoundError, which is expected.
- Node 20+ and yarn for Studio and the workflow canvas (`workflow/`).

## Dev site
1. `bench new-site hub.local` and install frappe, erpnext, hrms, finbyz, finbyzreach, finbyzai.
2. Site config: `"allow_tests": true`, `"mute_emails": 1`. Add `"finbyzai_hub_probe": 1` only to sync the probe agent and
   trigger (hub/probe.py); never on production.
3. Flow set-up: add one Flow Provider (Anthropic) with a key, then enable the models you need (Flow Model). The hub reads
   keys only through `flow_bridge.get_model` / `litellm_kwargs`; old LLM / LLM Provider keys are a logged fallback.
4. Flow runs its daemon in "local" mode: `ensure_running` starts it on demand, no supervisor entry is needed.

## Testing on a copy of real data (what we do before every production deploy)
1. Make a worktree of the branch to test: `git worktree add --detach ~/hubtest-wt <ref>` inside apps/finbyzai.
2. Restore the latest production backup into a throw-away site (`hubtest.local`, scheduler paused, emails muted). Skip the
   big log tables (Application Usage log, Version, Screen Screenshot Log, Error Log and similar) to keep it to ~6 minutes.
3. Run with the worktree first on the path: `PYTHONPATH=~/hubtest-wt bench --site hubtest.local migrate`, then the same
   prefix for `run-tests --module finbyzai.hub.tests.<module>` and for any smoke script.
4. Smoke test: call every AI Agent that has an `ai_function` through `AgentService(name).invoke(...)`, generate one real
   MOM, ask the website chatbot one question, call every GET-only Studio endpoint. Roll back the database at the end.
5. Drop the test database, the site folder and the worktree afterwards.

Known test set-up failures on a production copy (not code faults): Lead needs Organization Name (`company_name`), there
is no `_Test Company`, and tests that patch `frappe.db.get_value` break `frappe.get_roles`.

## Building the front end
Studio (`/ai`) and the workflow canvas (`/workflow`) are built from `workflow/`:
`cd apps/finbyzai/workflow && yarn build`. The outputs (`finbyzai/public/workflow`, `www/ai.html`, `www/workflow.html`)
are git-ignored, so run it after every pull. Desk scripts need `bench build --app finbyzai` when a bundle changes.

## Deploy order on production
backup, `git merge --ff-only`, `bench migrate`, `bench build --app finbyzai`, `yarn build` in workflow/, clear-cache,
HUP the web workers, restart background workers, then ping and check the Error Log.
