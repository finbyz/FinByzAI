import { FrappeProvider } from 'frappe-react-sdk'
import { BrowserRouter, Route, Routes, useLocation } from 'react-router-dom'
import { OperationsPage, RunDetailPage, RunsPage, WorkflowEditorPage, WorkflowListPage, WorkflowPerformancePage } from './pages/WorkflowPages'
import { EnrollmentPage } from './pages/EnrollmentPage'
import { AttemptExplorerPage } from './pages/AttemptExplorer'
import { TemplateGalleryPage } from './pages/TemplateGalleryPage'
import { RequireRole } from './pages/RequireRole'
import { Shell } from './studio/Shell'
import { HomePage } from './studio/HomePage'
import { AgentEditorPage, AgentsPage } from './studio/AgentsPage'
import { KnowledgePage, ModelsPage } from './studio/ConnectPages'
import { PromptsPage, SkillsPage, ToolsPage } from './studio/BuildPages'
import { EngineRoute } from './studio/EnginePage'
import { AutomationBuilderPage, AutomationsPage } from './studio/AutomationPages'
import { ApprovalsPage, RunDetailPage as StudioRunPage, RunsPage as StudioRunsPage, UsagePage } from './studio/MonitorPages'
import { ApiKeysPage, ChannelsPage, EnginesPage, McpServersPage, SettingsPage } from './studio/IntegrationPages'

const WORKFLOW_BASE = '/ai/workflows'
const OPERATE = ['Automation Operator', 'Automation Publisher']

/** The workflow canvas keeps its own router and its own paths, so nothing in it changes. */
function WorkflowZone() {
  return (
    <BrowserRouter basename={WORKFLOW_BASE}>
      <Shell zone="workflows" current="/workflows">
        <Routes>
          <Route index element={<WorkflowListPage />} />
          <Route path="operations" element={<RequireRole roles={OPERATE} what="open Operations"><OperationsPage /></RequireRole>} />
          <Route path="templates" element={<TemplateGalleryPage />} />
          <Route path="explorer" element={<AttemptExplorerPage />} />
          <Route path=":workflowId" element={<WorkflowEditorPage />} />
          <Route path=":workflowId/enrollment" element={<RequireRole roles={OPERATE} what="manage enrollment"><EnrollmentPage /></RequireRole>} />
          <Route path=":workflowId/runs" element={<RequireRole roles={OPERATE} what="open run history"><RunsPage /></RequireRole>} />
          <Route path=":workflowId/performance" element={<WorkflowPerformancePage />} />
          <Route path="runs/:runId" element={<RequireRole roles={OPERATE} what="open this run"><RunDetailPage /></RequireRole>} />
        </Routes>
      </Shell>
    </BrowserRouter>
  )
}

function Current({ children }: { children: (path: string) => React.ReactNode }) {
  const { pathname } = useLocation()
  return <>{children(pathname)}</>
}

function StudioZone() {
  return (
    <BrowserRouter basename="/ai">
      <Current>
        {(path) => (
          <Shell zone="studio" current={path}>
            <Routes>
              <Route index element={<HomePage />} />
              <Route path="agents" element={<AgentsPage />} />
              <Route path="agents/:agentId" element={<AgentEditorPage />} />
              <Route path="knowledge" element={<KnowledgePage />} />
              <Route path="tools" element={<ToolsPage />} />
              <Route path="skills" element={<SkillsPage />} />
              <Route path="prompts" element={<PromptsPage />} />
              <Route path="models" element={<ModelsPage />} />
              <Route path="automations" element={<AutomationsPage />} />
              <Route path="automations/:automationId" element={<AutomationBuilderPage />} />
              <Route path="mcp-servers" element={<McpServersPage />} />
              <Route path="channels" element={<ChannelsPage />} />
              <Route path="api-keys" element={<ApiKeysPage />} />
              <Route path="runs" element={<StudioRunsPage />} />
              <Route path="runs/:kind/:runId" element={<StudioRunPage />} />
              <Route path="usage" element={<UsagePage />} />
              <Route path="approvals" element={<ApprovalsPage />} />
              <Route path="engines" element={<EnginesPage />} />
              <Route path="settings" element={<SettingsPage />} />
              <Route path="*" element={<EngineRoute />} />
            </Routes>
          </Shell>
        )}
      </Current>
    </BrowserRouter>
  )
}

export default function App() {
  const legacy = window.location.pathname.startsWith('/workflow') && !window.location.pathname.startsWith(WORKFLOW_BASE)
  if (legacy) {
    window.location.replace(window.location.pathname.replace(/^\/workflow/, WORKFLOW_BASE) + window.location.search + window.location.hash)
    return null
  }
  const inWorkflows = window.location.pathname.startsWith(WORKFLOW_BASE)
  return (
    <FrappeProvider socketPort={window.frappe?.boot?.socketio_port ? String(window.frappe.boot.socketio_port) : undefined}>
      {inWorkflows ? <WorkflowZone /> : <StudioZone />}
    </FrappeProvider>
  )
}
